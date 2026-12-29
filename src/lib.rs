use octofhir_fhirpath::{Collection, EvaluationContext, FhirPathEngine, create_function_registry};
use octofhir_fhirschema::{FhirSchemaModelProvider, FhirValidator, FhirVersion, get_schemas};
use pyo3::{
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
};
use pythonize::pythonize;
use serde_json::Value;
use std::sync::Arc;
use tokio::runtime::{Builder, Runtime};

fn invalid(e: impl std::fmt::Display) -> PyErr {
    PyValueError::new_err(e.to_string())
}

fn parse(data: &[u8]) -> PyResult<Value> {
    let value: Value = serde_json::from_slice(data).map_err(invalid)?;
    if !value.is_object() {
        return Err(invalid("Expected a JSON object"));
    }
    Ok(value)
}

#[pyclass(frozen, module = "octofhir._native")]
struct Engine {
    release: FhirVersion,
    runtime: Runtime,
    model: Arc<FhirSchemaModelProvider>,
    path: Arc<FhirPathEngine>,
    validator: FhirValidator,
}

#[pymethods]
impl Engine {
    #[new]
    fn new(py: Python<'_>, version: &str) -> PyResult<Self> {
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
            let validator = FhirValidator::from_embedded(release, Some(path.clone()));
            Ok(Self {
                release,
                runtime,
                model,
                path,
                validator,
            })
        })
    }

    fn evaluate<'py>(
        &self,
        py: Python<'py>,
        expression: &str,
        data: &[u8],
    ) -> PyResult<Bound<'py, PyAny>> {
        let values = py.detach(|| {
            self.runtime.block_on(async {
                let input = Collection::from_json_resource(parse(data)?, Some(self.model.clone()))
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

    fn validate<'py>(&self, py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyAny>> {
        let result = py.detach(|| {
            self.runtime.block_on(async {
                let resource = Arc::new(parse(data)?);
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
                let plan = self
                    .validator
                    .prepare_validation(vec![kind.to_owned()])
                    .await
                    .map_err(invalid)?;
                Ok::<_, PyErr>(plan.validate_shared(&resource).await)
            })
        })?;
        Ok(pythonize(py, &result)?)
    }
}

#[pymodule]
fn _native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Engine>()
}
