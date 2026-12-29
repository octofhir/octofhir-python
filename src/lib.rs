mod input;
mod profiles;
use input::Input;
use octofhir_fhirpath::{Collection, EvaluationContext, FhirPathEngine, create_function_registry};
use octofhir_fhirschema::ValidationResult;
use octofhir_fhirschema::{FhirSchemaModelProvider, FhirValidator, FhirVersion, get_schemas};
use profiles::Profiles;
use pyo3::types::PyList;
use pyo3::{
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
};
use pythonize::pythonize;
use serde_json::Value;
use std::collections::HashMap;
use std::sync::Arc;
use tokio::runtime::{Builder, Runtime};

fn invalid(e: impl std::fmt::Display) -> PyErr {
    PyValueError::new_err(e.to_string())
}

#[pyclass(frozen, module = "octofhir._native")]
struct Engine {
    release: FhirVersion,
    runtime: Runtime,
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
            let runtime = Builder::new_current_thread()
                .build()
                .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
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
                runtime,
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
        let data = Input::read(data)?;
        let values = py.detach(|| {
            self.runtime.block_on(async {
                let input = Collection::from_json_resource(data.parse()?, Some(self.model.clone()))
                    .await
                    .map_err(invalid)?;
                let context = EvaluationContext::new(input, self.model.clone(), None, None, None);
                let result = self
                    .path
                    .evaluate(expression, &context)
                    .await
                    .map_err(invalid)?;
                Ok::<_, PyErr>(
                    result
                        .value
                        .iter()
                        .map(|item| item.to_json_value())
                        .collect::<Vec<_>>(),
                )
            })
        })?;
        Ok(pythonize(py, &values)?)
    }

    #[pyo3(signature=(data,profile=None))]
    fn validate<'py>(
        &self,
        py: Python<'py>,
        data: &Bound<'_, PyAny>,
        profile: Option<&str>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let input = Input::read(data)?;
        let result = py.detach(|| {
            self.runtime.block_on(async {
                let resource = Arc::new(input.parse()?);
                let root = self.root(&resource, profile)?;
                let plan = self
                    .validator
                    .prepare_validation(vec![root.to_owned()])
                    .await
                    .map_err(invalid)?;
                Ok::<_, PyErr>(plan.validate_shared(&resource).await)
            })
        })?;
        Ok(pythonize(py, &result)?)
    }

    #[pyo3(signature=(data,profile=None))]
    fn validate_many<'py>(
        &self,
        py: Python<'py>,
        data: &Bound<'_, PyList>,
        profile: Option<&str>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let inputs = data
            .iter()
            .map(|v| Input::read(&v))
            .collect::<PyResult<Vec<_>>>()?;
        let results = py.detach(|| {
            self.runtime.block_on(async {
                let mut plans = HashMap::new();
                let mut reports = Vec::<ValidationResult>::with_capacity(inputs.len());
                for input in inputs {
                    let resource = Arc::new(input.parse()?);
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
                }
                Ok::<_, PyErr>(reports)
            })
        })?;
        Ok(pythonize(py, &results)?)
    }
}

impl Engine {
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

#[pymodule]
fn _native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Engine>()
}
