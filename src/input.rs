use crate::invalid;
use pyo3::{
    exceptions::PyTypeError,
    prelude::*,
    pybacked::{PyBackedBytes, PyBackedStr},
    types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple},
};
use serde_json::{Map, Number, Value};

use octofhir_fhirpath::Collection;
use octofhir_fhirschema::{FhirSchemaModelProvider, FhirVersion};
use std::sync::Arc;
use tokio::sync::OnceCell;

pub struct Snapshot {
    json: Arc<Value>,
    // The FHIRPath node tree is distinct from serde_json. Build it only
    // on demand and never reuse a different release's type metadata.
    collection: OnceCell<(FhirVersion, Collection)>,
}

#[pyclass(frozen, module = "octofhir._native")]
pub struct ParsedResource(Arc<Snapshot>);

#[pymethods]
impl ParsedResource {
    #[new]
    fn new(py: Python<'_>, data: &Bound<'_, PyAny>) -> PyResult<Self> {
        let input = Input::read(data)?;
        py.detach(move || input.snapshot())
    }
}

pub enum Input {
    Shared(Arc<Snapshot>),
    Object(Value),
    Bytes(PyBackedBytes),
    Text(PyBackedStr),
}

impl Input {
    pub fn read(obj: &Bound<'_, PyAny>) -> PyResult<Self> {
        if let Ok(parsed) = obj.cast::<ParsedResource>() {
            Ok(Self::Shared(parsed.get().0.clone()))
        } else if obj.is_instance_of::<PyBytes>() {
            Ok(Self::Bytes(obj.extract()?))
        } else if obj.is_instance_of::<PyString>() {
            Ok(Self::Text(obj.extract()?))
        } else if obj.is_instance_of::<PyDict>() {
            Ok(Self::Object(convert(obj, &mut Vec::new())?))
        } else {
            Err(PyTypeError::new_err(
                "Expected a dict, JSON string or UTF-8 JSON bytes",
            ))
        }
    }

    pub fn snapshot(self) -> PyResult<ParsedResource> {
        match self {
            Self::Shared(s) => Ok(ParsedResource(s)),
            input => Ok(ParsedResource(Arc::new(Snapshot {
                json: input.shared()?,
                collection: OnceCell::new(),
            }))),
        }
    }

    pub async fn collection(
        self,
        release: FhirVersion,
        model: &Arc<FhirSchemaModelProvider>,
    ) -> PyResult<Collection> {
        let build = |value| Collection::from_json_resource_arc(value, Some(model.clone()));
        if let Self::Shared(s) = &self {
            let (cached, collection) = s
                .collection
                .get_or_try_init(|| async {
                    build(s.json.clone())
                        .await
                        .map(|c| (release, c))
                        .map_err(invalid)
                })
                .await?;
            if release == *cached {
                return Ok(collection.clone());
            }
        }
        build(self.shared()?).await.map_err(invalid)
    }

    pub fn shared(self) -> PyResult<Arc<Value>> {
        match self {
            Self::Shared(v) => Ok(v.json.clone()),
            input => input.parse().map(Arc::new),
        }
    }

    pub fn parse(self) -> PyResult<Value> {
        let v = match self {
            Self::Shared(_) => {
                return Err(invalid(
                    "A profile must be a StructureDefinition, not a parsed resource",
                ));
            }
            Self::Object(v) => v,
            Self::Bytes(data) => serde_json::from_slice(&data).map_err(invalid)?,
            Self::Text(data) => serde_json::from_str(&data).map_err(invalid)?,
        };
        if !v.is_object() {
            return Err(invalid("Expected a JSON object"));
        }
        Ok(v)
    }
}

// Copy Python strings once into the owned Rust tree. Track only ancestors so a
// repeated child is legal, while recursive lists and dicts fail before descent.
fn convert(obj: &Bound<'_, PyAny>, stack: &mut Vec<*mut pyo3::ffi::PyObject>) -> PyResult<Value> {
    if obj.is_none() {
        return Ok(Value::Null);
    }
    if obj.is_instance_of::<PyString>() {
        return Ok(Value::String(obj.extract()?));
    }
    if obj.is_instance_of::<PyBool>() {
        return Ok(Value::Bool(obj.extract()?));
    }
    if obj.is_instance_of::<PyInt>() {
        return obj
            .extract::<i64>()
            .map(Value::from)
            .or_else(|_| obj.extract::<u64>().map(Value::from));
    }
    if obj.is_instance_of::<PyFloat>() {
        return Number::from_f64(obj.extract()?)
            .map(Value::Number)
            .ok_or_else(|| invalid("Non-finite JSON number"));
    }
    if stack.len() >= 127 || stack.contains(&obj.as_ptr()) {
        return Err(invalid("Circular or deeply nested JSON input"));
    }
    stack.push(obj.as_ptr());
    let value = if let Ok(dict) = obj.cast::<PyDict>() {
        let mut map = Map::with_capacity(dict.len());
        for (key, value) in dict.iter() {
            map.insert(key.extract::<String>()?, convert(&value, stack)?);
        }
        Value::Object(map)
    } else if let Ok(list) = obj.cast::<PyList>() {
        Value::Array(
            list.iter()
                .map(|v| convert(&v, stack))
                .collect::<PyResult<_>>()?,
        )
    } else if let Ok(tuple) = obj.cast::<PyTuple>() {
        Value::Array(
            tuple
                .iter()
                .map(|v| convert(&v, stack))
                .collect::<PyResult<_>>()?,
        )
    } else {
        return Err(PyTypeError::new_err("Expected JSON-compatible values"));
    };
    stack.pop();
    Ok(value)
}
