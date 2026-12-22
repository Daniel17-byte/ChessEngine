use pyo3::{
    buffer::PyBuffer,
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
    types::PyByteArray,
};
use std::{
    ffi::{c_char, c_void, CStr, CString},
    sync::Mutex,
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
    pub(crate) fn evaluate(
        &self,
        py: Python<'_>,
        keys: &[crate::Position],
        delta: bool,
    ) -> PyResult<(Vec<f32>, Vec<f32>)> {
        let mut input = vec![0u8; keys.len() * crate::features::STRIDE];
        if delta {
            crate::features::fill_delta(&mut input, keys)?;
        } else {
            crate::features::fill_batch(&mut input, keys)?;
        }
        self.run(py, keys.len(), &input)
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
            let mut err = [0; 1024];
            for i in (0..rows).step_by(128) {
                let count = (rows - i).min(128);
                let ok = unsafe {
                    chess_ml_run(
                        model.0,
                        input[i * crate::features::STRIDE..].as_ptr(),
                        count,
                        self.moves,
                        policy[i * self.moves..].as_mut_ptr(),
                        value[i..].as_mut_ptr(),
                        err.as_mut_ptr(),
                    )
                };
                if ok == 0 {
                    return Err(failure(&err));
                }
            }
            Ok(())
        })?;
        Ok((policy, value))
    }
}
