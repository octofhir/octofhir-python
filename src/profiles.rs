use crate::{input::Input, invalid};
use octofhir_fhirschema::{
    FhirSchema, FhirSchemaModelProvider, SchemaProvider, StructureDefinition, translate,
};
use pyo3::prelude::*;
use std::{
    collections::{HashMap, HashSet},
    sync::Arc,
};

pub struct Profiles {
    core: Arc<FhirSchemaModelProvider>,
    by_url: HashMap<String, Arc<FhirSchema>>,
    missing: HashMap<String, String>,
}

#[async_trait::async_trait]
impl SchemaProvider for Profiles {
    async fn get_schema(&self, name: &str) -> Option<Arc<FhirSchema>> {
        if self.missing.contains_key(name) {
            return None;
        }
        match self.by_url.get(name) {
            Some(schema) => Some(schema.clone()),
            None => self.core.get_schema(name).await,
        }
    }
}

impl Profiles {
    pub fn build(core: Arc<FhirSchemaModelProvider>, inputs: Vec<Input>) -> PyResult<Self> {
        let mut by_url = HashMap::new();
        for input in inputs {
            let def: StructureDefinition =
                serde_json::from_value(input.parse()?).map_err(invalid)?;
            let url = &def.url;
            if def.resource_type != "StructureDefinition"
                || def.derivation.as_deref() != Some("constraint")
                || def.base_definition.as_deref().is_none_or(str::is_empty)
                || !url.contains(':')
                || url.contains('|')
                || url.chars().any(char::is_whitespace)
            {
                return Err(invalid(format!(
                    "Expected a constraint StructureDefinition with canonical URL and baseDefinition: {url}"
                )));
            }
            if core.get_schema_by_url_or_name(url).is_some() || by_url.contains_key(url) {
                return Err(invalid(format!("Duplicate or reserved profile URL: {url}")));
            }
            let mut translated = translate(def, None).map_err(invalid)?;
            // Embedded schemas are indexed by unversioned URL. Only strip a
            // version after checking that it matches the installed base.
            if let Some((url, version)) = translated.base.as_deref().and_then(|b| b.split_once('|'))
                && let Some(base) = core.get_schema_by_url_or_name(url)
            {
                if base.version.as_deref() != Some(version) {
                    return Err(invalid(format!("Wrong base version for {url}")));
                }
                translated.base = Some(url.to_string());
            }
            let schema = Arc::new(translated);
            if let Some(v) = schema.version.as_deref().filter(|v| !v.is_empty()) {
                by_url.insert(format!("{}|{}", schema.url, v), schema.clone());
            }
            by_url.insert(schema.url.clone(), schema);
        }
        // A guide can depend on another guide for just one resource type.
        // Keep unavailable roots out of the compiler, which otherwise stops
        // at a missing parent and would validate an incomplete chain.
        let mut missing = HashMap::new();
        for (key, schema) in &by_url {
            let mut seen = HashSet::new();
            let mut current = schema;
            while let Some(base) = &current.base {
                if !seen.insert(base) {
                    return Err(invalid(format!("Circular profile base: {base}")));
                }
                if let Some(parent) = by_url.get(base) {
                    if parent.type_name != schema.type_name {
                        return Err(invalid(format!("Incompatible base: {base}")));
                    }
                    current = parent;
                } else {
                    match core.get_schema_by_url_or_name(base) {
                        None => {
                            missing.insert(key.clone(), base.clone());
                        }
                        Some(parent) if parent.type_name != schema.type_name => {
                            return Err(invalid(format!("Incompatible base: {base}")));
                        }
                        _ => {}
                    }
                    break;
                }
            }
        }
        Ok(Self {
            core,
            by_url,
            missing,
        })
    }

    pub fn check(&self, url: &str, kind: &str) -> PyResult<()> {
        if let Some(base) = self.missing.get(url) {
            return Err(invalid(format!(
                "Missing base {base} for {url}. Load the dependency with packages."
            )));
        }
        let schema = self
            .by_url
            .get(url)
            .ok_or_else(|| invalid(format!("Unknown profile: {url}")))?;
        if schema.type_name != kind
            || schema.kind != "resource"
            || schema.abstract_type == Some(true)
        {
            return Err(invalid(format!("Cannot apply {url} to {kind}")));
        }
        Ok(())
    }
}
