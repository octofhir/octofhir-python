use crate::{Input, invalid, read_batch};
use octofhir_sof::{CompiledView, Dialect, SqlGenerator, ViewDefinition, create_table};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use pyo3_async_runtimes::tokio::{future_into_py, get_runtime};
use pythonize::pythonize;
use serde_json::Value;

#[pyclass(frozen, module = "octofhir._native")]
pub struct CompiledViewDefinition {
    compiled: CompiledView,
    definition: ViewDefinition,
}

fn dialect(name: &str) -> PyResult<Dialect> {
    match name {
        "postgres" => Ok(Dialect::Postgres),
        "duckdb" => Ok(Dialect::DuckDb),
        _ => Err(invalid("dialect must be postgres or duckdb")),
    }
}

// The SQL generator accepts raw relations. Keep identifiers separate, use
// the portable ASCII subset and reject PostgreSQL's silent identifier truncation.
fn identifier(name: &str) -> PyResult<String> {
    if name.len() > 63
        || !name.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
        || !name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
    {
        return Err(invalid(
            "Expected a SQL identifier matching [A-Za-z_][A-Za-z0-9_]{0,62}",
        ));
    }
    Ok(format!(r#""{name}""#))
}

#[pymethods]
impl CompiledViewDefinition {
    #[new]
    fn new(py: Python<'_>, definition: &Bound<'_, PyAny>) -> PyResult<Self> {
        let input = Input::read(definition)?;
        py.detach(|| {
            let value = input.shared()?;
            // SQL on FHIR 2.x examples use the logical model URL in Binary.data.
            if value.get("resourceType").is_some_and(|v| {
                v != "ViewDefinition"
                    && v != "https://sql-on-fhir.org/ig/StructureDefinition/ViewDefinition"
            }) {
                return Err(invalid("Expected a ViewDefinition"));
            }
            let view = ViewDefinition::from_json(&value).map_err(invalid)?;
            // compile() also validates select structure and output column names.
            let compiled = get_runtime()
                .block_on(CompiledView::compile(&view))
                .map_err(invalid)?;
            Ok(Self {
                compiled,
                definition: view,
            })
        })
    }

    #[getter]
    fn columns(&self) -> Vec<&str> {
        self.compiled
            .columns()
            .iter()
            .map(|c| c.name.as_str())
            .collect()
    }

    #[getter]
    fn resource_type(&self) -> &str {
        self.compiled.resource_type()
    }

    #[pyo3(signature=(dialect_name, table, schema, resource_column, status_column))]
    fn to_sql(
        &self,
        py: Python<'_>,
        dialect_name: &str,
        table: Option<&str>,
        schema: Option<&str>,
        resource_column: &str,
        status_column: Option<&str>,
    ) -> PyResult<String> {
        let d = dialect(dialect_name)?;
        self.check_names(d)?;
        let mut source = identifier(table.unwrap_or(&self.resource_type().to_ascii_lowercase()))?;
        if let Some(schema) = schema {
            source = format!("{}.{source}", identifier(schema)?);
        }
        let resource = identifier(resource_column)?;
        let path = if d == Dialect::DuckDb {
            "$.resourceType"
        } else {
            "resourceType"
        };
        // Only the validated resource name appears in a SQL literal.
        let mut relation = format!(
            "(SELECT {resource} AS resource FROM {source} WHERE ({resource} ->> '{path}') = '{}'",
            self.resource_type()
        );
        if let Some(status) = status_column {
            relation.push_str(&format!(" AND {} <> 'deleted'", identifier(status)?));
        }
        relation.push(')');
        py.detach(|| {
            SqlGenerator::new()
                .with_dialect(d)
                .with_source(relation)
                .with_row_filter(None)
                .generate(&self.definition)
                .map(|query| query.sql)
                .map_err(invalid)
        })
    }

    fn to_ddl(&self, py: Python<'_>, table: &str, dialect_name: &str) -> PyResult<String> {
        let d = dialect(dialect_name)?;
        self.check_names(d)?;
        identifier(table)?;
        py.detach(|| {
            let query = SqlGenerator::new()
                .with_dialect(d)
                .generate(&self.definition)
                .map_err(invalid)?;
            Ok(create_table(table, &query.columns, d))
        })
    }

    fn run<'py>(&self, py: Python<'py>, data: &Bound<'_, PyList>) -> PyResult<Bound<'py, PyList>> {
        let inputs = read_batch(data)?;
        let rows = py.detach(|| get_runtime().block_on(self.batch(inputs)))?;
        self.to_python(py, rows)
    }

    fn run_async(slf: Py<Self>, py: Python<'_>, data: Py<PyList>) -> PyResult<Bound<'_, PyAny>> {
        future_into_py(py, async move {
            let inputs = Python::attach(|py| read_batch(data.bind(py)))?;
            let rows = slf.get().batch(inputs).await?;
            Python::attach(|py| Ok(slf.get().to_python(py, rows)?.unbind()))
        })
    }
}

impl CompiledViewDefinition {
    fn check_names(&self, d: Dialect) -> PyResult<()> {
        identifier(self.resource_type())?;
        let mut seen = std::collections::HashSet::new();
        for name in self.columns() {
            identifier(name)?;
            if d == Dialect::DuckDb && !seen.insert(name.to_ascii_lowercase()) {
                return Err(invalid("DuckDB column names must be unique ignoring case"));
            }
        }
        Ok(())
    }

    async fn batch(&self, inputs: Vec<Input>) -> PyResult<Vec<Vec<Value>>> {
        let mut rows = Vec::new();
        for input in inputs {
            let resource = input.shared()?;
            if resource
                .get("resourceType")
                .and_then(Value::as_str)
                .is_none_or(|s| s.trim().is_empty())
            {
                return Err(invalid("Expected a resource with a nonempty resourceType"));
            }
            rows.extend(
                self.compiled
                    .execute_resource(&resource)
                    .await
                    .map_err(invalid)?,
            );
        }
        Ok(rows)
    }

    fn to_python<'py>(
        &self,
        py: Python<'py>,
        rows: Vec<Vec<Value>>,
    ) -> PyResult<Bound<'py, PyList>> {
        // Share Python column names across rows. Avoid cloning the cell values
        // into intermediate JSON objects or sorting keys alphabetically.
        let keys: Vec<_> = self
            .compiled
            .columns()
            .iter()
            .map(|c| PyString::new(py, &c.name))
            .collect();
        let result = PyList::empty(py);
        for row in rows {
            let record = PyDict::new(py);
            for (key, value) in keys.iter().zip(row) {
                record.set_item(key, pythonize(py, &value)?)?;
            }
            result.append(record)?;
        }
        Ok(result)
    }
}
