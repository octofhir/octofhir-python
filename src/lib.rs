mod input;
mod mapping;
mod profiles;
mod sof;
mod units;
use input::Input;
use input::ParsedResource;
use octofhir_fhirpath::{EvaluationContext, FhirPathEngine, create_function_registry};
use octofhir_fhirschema::ValidationResult;
use octofhir_fhirschema::{FhirSchemaModelProvider, FhirValidator, FhirVersion, get_schemas};
use profiles::Profiles;
use pyo3::types::PyList;
use pyo3::{exceptions::PyValueError, prelude::*};
use pyo3_async_runtimes::tokio::{future_into_py, get_runtime};
use pythonize::pythonize;
use serde_json::Value;
use std::collections::HashMap;
use std::sync::Arc;

fn invalid(e: impl std::fmt::Display) -> PyErr {
    PyValueError::new_err(e.to_string())
}

#[pyclass(frozen, module = "octofhir._native")]
struct Engine {
    release: FhirVersion,
    model: Arc<FhirSchemaModelProvider>,
    path: Arc<FhirPathEngine>,
    validator: FhirValidator,
    profiles: Option<Arc<Profiles>>,
}

#[pymethods]
impl Engine {
    #[new]
    fn new(py: Python<'_>, version: &str, definitions: &Bound<'_, PyList>) -> PyResult<Self> {
        let inputs = definitions
            .iter()
            .map(|item| Input::read(&item))
            .collect::<PyResult<Vec<_>>>()?;
        let release = match version {
            "R4" => FhirVersion::R4,
            "R4B" => FhirVersion::R4B,
            "R5" => FhirVersion::R5,
            "R6" => FhirVersion::R6,
            _ => return Err(invalid("Expected R4, R4B, R5 or R6")),
        };
        py.detach(move || {
            if get_schemas(release).is_empty() {
                return Err(invalid("Release not embedded in this build"));
            }
            let runtime = get_runtime();
            let model = Arc::new(FhirSchemaModelProvider::from_embedded(release));
            let path = Arc::new(
                runtime
                    .block_on(FhirPathEngine::new(
                        Arc::new(create_function_registry()),
                        model.clone(),
                    ))
                    .map_err(invalid)?,
            );
            let (validator, profiles) = if inputs.is_empty() {
                (
                    FhirValidator::from_embedded(release, Some(path.clone())),
                    None,
                )
            } else {
                let provider = Arc::new(Profiles::build(model.clone(), inputs)?);
                let validator = FhirValidator::new_with_fhirpath(provider.clone(), path.clone())
                    .with_core_release(release);
                (validator, Some(provider))
            };
            Ok(Self {
                release,
                model,
                path,
                validator,
                profiles,
            })
        })
    }

    fn evaluate<'py>(
        &self,
        py: Python<'py>,
        expression: &str,
        data: &Bound<'_, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let input = Input::read(data)?;
        let result = py.detach(|| get_runtime().block_on(self.query(expression, input)))?;
        Ok(pythonize(py, &result)?)
    }

    fn evaluate_async<'py>(
        slf: Py<Self>,
        py: Python<'py>,
        expression: String,
        data: Py<PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        future_into_py(py, async move {
            let input = Python::attach(|py| Input::read(data.bind(py)))?;
            let values = slf.get().query(&expression, input).await?;
            Python::attach(|py| Ok(pythonize(py, &values)?.unbind()))
        })
    }

    #[pyo3(signature=(data,profile=None))]
    fn validate<'py>(
        &self,
        py: Python<'py>,
        data: &Bound<'_, PyAny>,
        profile: Option<&str>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let input = Input::read(data)?;
        let result = py.detach(|| get_runtime().block_on(self.check(input, profile)))?;
        Ok(pythonize(py, &result)?)
    }

    fn validate_async<'py>(
        slf: Py<Self>,
        py: Python<'py>,
        data: Py<PyAny>,
        profile: Option<String>,
    ) -> PyResult<Bound<'py, PyAny>> {
        future_into_py(py, async move {
            let input = Python::attach(|py| Input::read(data.bind(py)))?;
            let report = slf.get().check(input, profile.as_deref()).await?;
            Python::attach(|py| Ok(pythonize(py, &report)?.unbind()))
        })
    }

    #[pyo3(signature=(data,profile=None))]
    fn validate_many<'py>(
        &self,
        py: Python<'py>,
        data: &Bound<'_, PyList>,
        profile: Option<&str>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let inputs = read_batch(data)?;
        let reports = py.detach(|| get_runtime().block_on(self.batch(inputs, profile)))?;
        Ok(pythonize(py, &reports)?)
    }

    fn validate_many_async<'py>(
        slf: Py<Self>,
        py: Python<'py>,
        data: Py<PyList>,
        profile: Option<String>,
    ) -> PyResult<Bound<'py, PyAny>> {
        future_into_py(py, async move {
            let inputs = Python::attach(|py| read_batch(data.bind(py)))?;
            let reports = slf.get().batch(inputs, profile.as_deref()).await?;
            Python::attach(|py| Ok(pythonize(py, &reports)?.unbind()))
        })
    }
}

fn read_batch(data: &Bound<'_, PyList>) -> PyResult<Vec<Input>> {
    data.iter().map(|v| Input::read(&v)).collect()
}

impl Engine {
    async fn query(&self, expression: &str, input: Input) -> PyResult<Vec<Value>> {
        let collection = input.collection(self.release, &self.model).await?;
        let context = EvaluationContext::new(collection, self.model.clone(), None, None, None);
        let result = self
            .path
            .evaluate(expression, &context)
            .await
            .map_err(invalid)?;
        Ok(result
            .value
            .iter()
            .map(|item| item.to_json_value())
            .collect())
    }

    async fn check(&self, input: Input, profile: Option<&str>) -> PyResult<ValidationResult> {
        let resource = input.shared()?;
        let root = self.root(&resource, profile)?;
        let plan = self
            .validator
            .prepare_validation(vec![root.to_owned()])
            .await
            .map_err(invalid)?;
        Ok(plan.validate_shared(&resource).await)
    }

    async fn batch(
        &self,
        inputs: Vec<Input>,
        profile: Option<&str>,
    ) -> PyResult<Vec<ValidationResult>> {
        let mut plans = HashMap::new();
        let mut reports = Vec::with_capacity(inputs.len());
        for input in inputs {
            let resource = input.shared()?;
            let root = self.root(&resource, profile)?;
            if !plans.contains_key(root) {
                let plan = self
                    .validator
                    .prepare_validation(vec![root.to_owned()])
                    .await
                    .map_err(invalid)?;
                plans.insert(root.to_owned(), plan);
            }
            reports.push(plans[root].validate_shared(&resource).await);
            if reports.len() % 32 == 0 {
                tokio::task::yield_now().await;
            }
        }
        Ok(reports)
    }

    fn root<'a>(&self, resource: &'a Value, profile: Option<&'a str>) -> PyResult<&'a str> {
        let kind = resource["resourceType"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or_else(|| invalid("Expected a non-empty resourceType string"))?;
        // A schema can also describe a primitive, a datatype or an abstract base.
        let concrete = get_schemas(self.release).get(kind).is_some_and(|schema| {
            schema.kind == "resource"
                && schema.type_name == kind
                && schema.abstract_type != Some(true)
                && schema.derivation.as_deref() != Some("constraint")
        });
        if !concrete {
            return Err(invalid(
                "Expected a concrete resourceType for this FHIR release",
            ));
        }

        if let Some(url) = profile {
            self.profiles
                .as_ref()
                .ok_or_else(|| invalid("No profiles loaded"))?
                .check(url, kind)?;
            Ok(url)
        } else {
            Ok(kind)
        }
    }
}

#[pyfunction]
fn parse_async(py: Python<'_>, data: Py<PyAny>) -> PyResult<Bound<'_, PyAny>> {
    future_into_py(py, async move {
        let input = Python::attach(|py| Input::read(data.bind(py)))?;
        input.snapshot()
    })
}

// Local package readers and user-provided sync iterators can block.
// Keep them off both the Python event loop and Tokio's async workers.
#[pyfunction]
fn blocking(py: Python<'_>, callback: Py<PyAny>) -> PyResult<Bound<'_, PyAny>> {
    future_into_py(py, async move {
        tokio::task::spawn_blocking(move || Python::attach(|py| callback.call0(py)))
            .await
            .map_err(|e| pyo3::exceptions::PyRuntimeError::new_err(e.to_string()))?
    })
}

#[pymodule]
fn _native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    mapping::register(module)?;
    units::register(module)?;
    module.add_class::<sof::CompiledViewDefinition>()?;
    module.add_function(wrap_pyfunction!(blocking, module)?)?;
    module.add_class::<ParsedResource>()?;
    module.add_function(wrap_pyfunction!(parse_async, module)?)?;
    module.add_class::<Engine>()
}
