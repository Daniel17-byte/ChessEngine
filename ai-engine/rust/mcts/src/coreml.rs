use pyo3::IntoPyObjectExt;
use pyo3::{
    buffer::PyBuffer,
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
    types::PyByteArray,
};
use std::{
    ffi::{c_char, c_void, CStr, CString},
    sync::{mpsc, Mutex, OnceLock},
};

extern "C" {
    fn chess_ml_load(path: *const c_char, error: *mut c_char) -> *mut c_void;
    fn chess_ml_release(handle: *mut c_void);
    fn chess_ml_run(
        handle: *mut c_void,
        input: *const u8,
        rows: usize,
        moves: usize,
        policy: *mut f32,
        value: *mut f32,
        error: *mut c_char,
    ) -> i32;
}

struct Model(*mut c_void);
// Retained MLModel, accessed only under the session mutex.
unsafe impl Send for Model {}
impl Drop for Model {
    fn drop(&mut self) {
        unsafe { chess_ml_release(self.0) }
    }
}

#[pyclass(frozen)]
pub struct CoreML {
    model: Mutex<Model>,
    encoder: OnceLock<mpsc::SyncSender<Job>>,
    moves: usize,
}

fn failure(buf: &[c_char; 1024]) -> PyErr {
    PyRuntimeError::new_err(
        unsafe { CStr::from_ptr(buf.as_ptr()) }
            .to_string_lossy()
            .into_owned(),
    )
}

fn output(py: Python<'_>, data: &[f32]) -> Py<PyByteArray> {
    // PyByteArray copies the initialized floats before the Vec drops.
    let bytes =
        unsafe { std::slice::from_raw_parts(data.as_ptr().cast(), std::mem::size_of_val(data)) };
    PyByteArray::new(py, bytes).unbind()
}

#[pymethods]
impl CoreML {
    #[new]
    fn new(py: Python<'_>, path: &str, moves: usize) -> PyResult<Self> {
        if !(1..=65536).contains(&moves) {
            return Err(PyValueError::new_err("Invalid policy width"));
        }
        let path = CString::new(path)?;
        py.allow_threads(move || {
            let mut err = [0; 1024];
            let ptr = unsafe { chess_ml_load(path.as_ptr(), err.as_mut_ptr()) };
            if ptr.is_null() {
                return Err(failure(&err));
            }
            Ok(Self {
                model: Mutex::new(Model(ptr)),
                encoder: OnceLock::new(),
                moves,
            })
        })
    }

    fn predict(
        &self,
        py: Python<'_>,
        board: PyBuffer<f32>,
    ) -> PyResult<(Py<PyByteArray>, Py<PyByteArray>)> {
        let &[rows, 18, 8, 8] = board.shape() else {
            return Err(PyValueError::new_err("Expected [batch,18,8,8]"));
        };
        let input = board.to_vec(py)?;
        let (policy, value) = self.run(py, rows, unsafe {
            // Read only the initialized bytes of this owned float vector.
            std::slice::from_raw_parts(
                input.as_ptr().cast(),
                std::mem::size_of_val(input.as_slice()),
            )
        })?;
        Ok((output(py, &policy), output(py, &value)))
    }
}

impl CoreML {
    // One bounded queue per model. The worker never holds the GIL or a tree reference.
    fn encoder(&self) -> PyResult<&mpsc::SyncSender<Job>> {
        if let Some(tx) = self.encoder.get() {
            return Ok(tx);
        }
        let (tx, rx) = mpsc::sync_channel::<Job>(1);
        std::thread::Builder::new()
            .name("coreml-planes".into())
            .spawn(move || {
                for job in rx {
                    let mut input = job.input;
                    let result = encode(&mut input, &job.keys, job.delta).map(|_| input);
                    let _ = job.reply.send(result);
                }
            })?;
        Ok(self.encoder.get_or_init(|| tx))
    }

    pub(crate) fn evaluate(
        &self,
        py: Python<'_>,
        keys: &[crate::Position],
        delta: bool,
        buffers: &mut Buffers,
    ) -> PyResult<()> {
        let n = keys.len();
        let chunk = if buffers.chunk == 0 {
            128
        } else {
            buffers.chunk
        };
        let encoder = if buffers.chunk > 0 && n > chunk {
            Some(self.encoder()?)
        } else {
            None
        };
        buffers.policy.resize(
            n.checked_mul(self.moves)
                .ok_or_else(|| PyValueError::new_err("Batch too large"))?,
            0.,
        );
        buffers.values.resize(n, 0.);
        py.allow_threads(|| {
            let mut chunks = keys.chunks(chunk);
            let Some(first) = chunks.next() else {
                return Ok(());
            };
            encode(&mut buffers.input, first, delta)?;
            let model = self
                .model
                .lock()
                .map_err(|_| PyRuntimeError::new_err("CoreML lock poisoned"))?;
            let mut offset = 0;
            loop {
                let next = chunks.next();
                let pending = if let (Some(worker), Some(part)) = (encoder, next) {
                    let (reply, rx) = mpsc::channel();
                    worker
                        .send(Job {
                            keys: part.to_vec(),
                            delta,
                            input: std::mem::take(&mut buffers.spare),
                            reply,
                        })
                        .map_err(|_| PyRuntimeError::new_err("CoreML encoder stopped"))?;
                    Some(rx)
                } else {
                    None
                };
                let end = (offset + chunk).min(n);
                model.infer(
                    &buffers.input,
                    self.moves,
                    &mut buffers.policy[offset * self.moves..end * self.moves],
                    &mut buffers.values[offset..end],
                )?;
                offset = end;
                if let Some(rx) = pending {
                    let prepared = rx
                        .recv()
                        .map_err(|_| PyRuntimeError::new_err("CoreML encoder stopped"))??;
                    buffers.spare = std::mem::replace(&mut buffers.input, prepared);
                    buffers.overlaps += 1;
                } else if let Some(part) = next {
                    encode(&mut buffers.input, part, delta)?;
                } else {
                    break;
                }
            }
            Ok(())
        })
    }

    fn run(&self, py: Python<'_>, rows: usize, input: &[u8]) -> PyResult<(Vec<f32>, Vec<f32>)> {
        if rows.checked_mul(crate::features::STRIDE) != Some(input.len()) {
            return Err(PyValueError::new_err("Invalid input length"));
        }
        let mut policy = vec![
            0f32;
            rows.checked_mul(self.moves)
                .ok_or_else(|| PyValueError::new_err("Batch too large"))?
        ];
        let mut value = vec![0f32; rows];
        py.allow_threads(|| -> PyResult<()> {
            let model = self
                .model
                .lock()
                .map_err(|_| PyRuntimeError::new_err("CoreML lock poisoned"))?;
            for i in (0..rows).step_by(128) {
                let end = (i + 128).min(rows);
                model.infer(
                    &input[i * crate::features::STRIDE..end * crate::features::STRIDE],
                    self.moves,
                    &mut policy[i * self.moves..end * self.moves],
                    &mut value[i..end],
                )?;
            }
            Ok(())
        })?;
        Ok((policy, value))
    }
}

impl Model {
    fn infer(
        &self,
        input: &[u8],
        moves: usize,
        policy: &mut [f32],
        values: &mut [f32],
    ) -> PyResult<()> {
        let rows = values.len();
        if !(1..=128).contains(&rows)
            || input.len() != rows * crate::features::STRIDE
            || policy.len() != rows * moves
        {
            return Err(PyValueError::new_err("Invalid CoreML chunk"));
        }
        let mut err = [0; 1024];
        // The synchronous bridge copies the input and writes both exact-size heads.
        let ok = unsafe {
            chess_ml_run(
                self.0,
                input.as_ptr(),
                rows,
                moves,
                policy.as_mut_ptr(),
                values.as_mut_ptr(),
                err.as_mut_ptr(),
            )
        };
        if ok == 0 {
            return Err(failure(&err));
        }
        Ok(())
    }
}

#[derive(Default)]
pub(crate) struct Buffers {
    input: Vec<u8>,
    spare: Vec<u8>,
    pub policy: Vec<f32>,
    pub values: Vec<f32>,
    pub chunk: usize,
    pub overlaps: usize,
}

struct Job {
    keys: Vec<crate::Position>,
    delta: bool,
    input: Vec<u8>,
    reply: mpsc::Sender<PyResult<Vec<u8>>>,
}

fn encode(input: &mut Vec<u8>, keys: &[crate::Position], delta: bool) -> PyResult<()> {
    // Both sparse encoders expect empty planes, including the first row per side.
    input.clear();
    input.resize(keys.len() * crate::features::STRIDE, 0);
    if delta {
        crate::features::fill_delta(input, keys)
    } else {
        crate::features::fill_batch(input, keys)
    }
}

// A mixed-backend review may read the main tree, but writes to its own table.
// Hold no borrow of either cache across a CoreML call (which releases the GIL).
#[pyclass]
pub struct ReviewNet {
    model: Py<CoreML>,
    policy: Py<crate::policy::Policy>,
    base: Option<Py<crate::table::Predictions>>,
    cache: Py<crate::table::Predictions>,
    buffers: Buffers,
    #[pyo3(get)]
    calls: usize,
}

#[pymethods]
impl ReviewNet {
    #[new]
    fn new(
        model: Py<CoreML>,
        policy: Py<crate::policy::Policy>,
        cache: Py<crate::table::Predictions>,
        base: Option<Py<crate::table::Predictions>>,
    ) -> Self {
        Self {
            model,
            policy,
            base,
            cache,
            buffers: Buffers::default(),
            calls: 0,
        }
    }
    fn prediction<'py>(
        &mut self,
        py: Python<'py>,
        key: crate::Position,
        factory: &Bound<'py, PyAny>,
        value_only: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let mut row = None;
        for table in self.base.iter().chain(std::iter::once(&self.cache)) {
            row = table.bind(py).try_borrow()?.get(py, key);
            if row.is_some() {
                break;
            }
        }
        let entry = match row {
            Some(entry) => entry.into_bound(py),
            None => {
                self.model
                    .get()
                    .evaluate(py, &[key], false, &mut self.buffers)?;
                self.calls += 1;
                let data = &self.buffers;
                if !data.values[0].is_finite() || data.policy.iter().any(|v| !v.is_finite()) {
                    return Err(PyRuntimeError::new_err(
                        "Nonfinite CoreML review prediction",
                    ));
                }
                let mut cache = self.cache.bind(py).try_borrow_mut()?;
                self.policy.get().pack(
                    py,
                    &mut cache,
                    vec![key],
                    data.policy.len(),
                    |i| data.policy[i],
                    |_| f64::from(data.values[0]),
                    None,
                )?;
                cache
                    .get(py, key)
                    .ok_or_else(|| PyRuntimeError::new_err("Missing review prediction"))?
                    .into_bound(py)
            }
        };
        if let Ok(p) = entry.downcast::<crate::policy::Packed>() {
            if value_only {
                return p.get().value.into_bound_py_any(py);
            }
            return p.get().unpack(py, factory)?.into_bound_py_any(py);
        }
        if value_only {
            entry.get_item(1)
        } else {
            Ok(entry)
        }
    }
}
