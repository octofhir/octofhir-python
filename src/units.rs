use crate::invalid;
use pyo3::prelude::*;

#[pyfunction]
fn ucum_validate(code: &str) -> bool {
    octofhir_ucum::validate(code).is_ok()
}

#[pyfunction]
fn ucum_comparable(source: &str, target: &str) -> PyResult<bool> {
    octofhir_ucum::is_comparable(source, target).map_err(invalid)
}

#[pyclass(frozen, module = "octofhir.ucum")]
struct Converter(octofhir_ucum::UnitConverter);

#[pymethods]
impl Converter {
    #[new]
    fn new(source: &str, target: &str) -> PyResult<Self> {
        octofhir_ucum::UnitConverter::new(source, target)
            .map(Self)
            .map_err(invalid)
    }

    fn convert(&self, value: f64) -> PyResult<f64> {
        self.0.convert(value).map_err(invalid)
    }

    fn convert_many(&self, py: Python<'_>, mut values: Vec<f64>) -> PyResult<Vec<f64>> {
        py.detach(|| {
            for (i, n) in values.iter_mut().enumerate() {
                *n = self
                    .0
                    .convert(*n)
                    .map_err(|e| invalid(format!("values[{i}]: {e}")))?;
            }
            Ok(values)
        })
    }
}

pub fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(ucum_validate, module)?)?;
    module.add_function(wrap_pyfunction!(ucum_comparable, module)?)?;
    module.add_class::<Converter>()
}
