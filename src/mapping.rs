use crate::{input::Input, invalid};
use fml_check::{CoreDefinitions, Release};
use fml_engine::{Engine, FhirPathExpressions};
use pyo3::prelude::*;
use pyo3_async_runtimes::tokio::get_runtime;
use pythonize::pythonize;
use serde_json::json;
use std::sync::Arc;

fn release(version: &str) -> PyResult<Release> {
    match version {
        "R4" => Ok(Release::R4),
        "R4B" => Ok(Release::R4B),
        "R5" => Ok(Release::R5),
        "R6" => Ok(Release::R6),
        _ => Err(invalid("Expected R4, R4B, R5 or R6")),
    }
}

#[pyfunction(name = "fml_check")]
fn check_source<'py>(py: Python<'py>, source: &str, version: &str) -> PyResult<Bound<'py, PyAny>> {
    let version = release(version)?;
    let issues = py.detach(|| {
        let parsed = fml_syntax::parse(source);
        let defs = CoreDefinitions::new(version);
        parsed.diagnostics().iter().chain(&fml_check::check(&parsed.tree(),&defs)).map(|d|json!({
            "severity":format!("{:?}",d.severity).to_lowercase(),
            "message":d.message,"start":u32::from(d.range.start()),"end":u32::from(d.range.end())
        })).collect::<Vec<_>>()
    });
    Ok(pythonize(py, &issues)?)
}

#[pyclass(frozen, module = "octofhir._native")]
struct CompiledMap {
    map: Arc<fml_model::StructureMap>,
    version: Release,
    defs: CoreDefinitions,
    expressions: tokio::sync::OnceCell<FhirPathExpressions>,
}

#[pymethods]
impl CompiledMap {
    #[new]
    fn new(py: Python<'_>, source: &str, version: &str) -> PyResult<Self> {
        let version = release(version)?;
        py.detach(|| {
            let compiled = fml_model::compile(source);
            if let Some(d) = compiled
                .diagnostics
                .iter()
                .find(|d| d.severity == fml_syntax::Severity::Error)
            {
                return Err(invalid(&d.message));
            }
            Ok(Self {
                map: Arc::new(compiled.map),
                version,
                defs: CoreDefinitions::new(version),
                expressions: tokio::sync::OnceCell::new(),
            })
        })
    }

    fn structure_map<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let json = match self.version {
            Release::R4 | Release::R4B => fml_model::to_r4(&self.map).json,
            _ => serde_json::to_value(&*self.map).map_err(invalid)?,
        };
        Ok(pythonize(py, &json)?)
    }

    fn transform<'py>(
        &self,
        py: Python<'py>,
        resource: &Bound<'_, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let input = Input::read(resource)?;
        let out = py.detach(|| {
            get_runtime().block_on(async {
                let value = input.shared()?;
                let provider = self
                    .expressions
                    .get_or_try_init(|| FhirPathExpressions::new(self.version))
                    .await
                    .map_err(invalid)?;
                Engine::new(&self.defs, provider)
                    .transform_shared(&self.map, value.as_ref())
                    .await
                    .map_err(invalid)
            })
        })?;
        let result = pyo3::types::PyDict::new(py);
        result.set_item("target", pythonize(py, &out.target)?)?;
        result.set_item("warnings", out.warnings)?;
        result.set_item("log", out.log)?;
        result.set_item("produced", pythonize(py, &out.produced)?)?;
        Ok(result.into_any())
    }
}

pub fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(check_source, module)?)?;
    module.add_class::<CompiledMap>()
}
