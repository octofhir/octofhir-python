fn invalid(e: impl std::fmt::Display) -> PyErr {
    pyo3::exceptions::PyValueError::new_err(e.to_string())
}
use octofhir_canonical_core::{CanonicalManager, FcmConfig, PackageSpec};
use pyo3::{
    exceptions::{PyFileNotFoundError, PyRuntimeError},
    prelude::*,
};
use pyo3_async_runtimes::tokio::{future_into_py, get_runtime};
use std::path::PathBuf;
use tokio::sync::{Mutex, OnceCell};

fn failure(e: impl std::fmt::Display) -> PyErr {
    PyRuntimeError::new_err(e.to_string())
}

#[pyclass(frozen, module = "octofhir_canonical")]
pub struct Manager {
    config: FcmConfig,
    manager: OnceCell<CanonicalManager>,
    writes: Mutex<()>,
}

#[pymethods]
impl Manager {
    #[new]
    fn new(root: PathBuf, registry: Option<String>) -> PyResult<Self> {
        let mut config = FcmConfig::default();
        config.storage.cache_dir = root.join("cache");
        config.storage.packages_dir = root.join("packages");
        if let Some(url) = registry {
            if !url.starts_with("https://") && !url.starts_with("http://") {
                return Err(invalid("Expected an HTTP(S) registry URL"));
            }
            config.registry.url = url.trim_end_matches('/').to_owned();
            config.registry.fallbacks.clear();
            config.registry.extra.clear();
        }
        Ok(Self {
            config,
            manager: OnceCell::new(),
            writes: Mutex::new(()),
        })
    }

    fn install(
        &self,
        py: Python<'_>,
        name: String,
        version: String,
        offline: bool,
    ) -> PyResult<PathBuf> {
        py.detach(|| get_runtime().block_on(self.resolve(name, version, offline)))
    }

    fn install_async(
        slf: Py<Self>,
        py: Python<'_>,
        name: String,
        version: String,
        offline: bool,
    ) -> PyResult<Bound<'_, PyAny>> {
        future_into_py(py, async move {
            slf.get().resolve(name, version, offline).await
        })
    }
}

impl Manager {
    async fn resolve(&self, name: String, version: String, offline: bool) -> PyResult<PathBuf> {
        if !name.starts_with(|c: char| c.is_ascii_alphanumeric())
            || !name
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b".-_".contains(&b))
            || semver::Version::parse(&version).is_err()
        {
            return Err(invalid(
                "Expected a package name and an exact numeric release, e.g. hl7.fhir.us.core and 6.1.0",
            ));
        }
        let _guard = self.writes.lock().await;
        let manager = self
            .manager
            .get_or_try_init(|| async {
                CanonicalManager::new(self.config.clone())
                    .await
                    .map_err(failure)
            })
            .await?;
        if offline {
            if !manager
                .storage()
                .has_package(&name, &version)
                .await
                .map_err(failure)?
            {
                return Err(PyFileNotFoundError::new_err(format!(
                    "{name}@{version} is not cached"
                )));
            }
        } else {
            // Use the dependency resolver without refreshing a CLI project's
            // fcm.lock in the calling application's working directory.
            manager
                .install_packages_parallel(vec![PackageSpec {
                    name: name.clone(),
                    version: version.clone(),
                    priority: 1,
                    url: None,
                }])
                .await
                .map_err(failure)?;
        }
        manager.package_dir(&name, &version).await.map_err(failure)
    }
}

// Python can finalize this object on any thread. Deadpool schedules SQLite
// connection cleanup on Tokio even when the last reference is dropped.
impl Drop for Manager {
    fn drop(&mut self) {
        if let Some(manager) = self.manager.take() {
            let _context = get_runtime().enter();
            drop(manager);
        }
    }
}

#[pymodule]
fn octofhir_canonical(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Manager>()
}
