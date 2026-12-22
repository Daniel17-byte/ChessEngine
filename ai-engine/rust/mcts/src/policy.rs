//! Store legal priors without allocating a Python Move and dict entry per edge.
use crate::{build, generate, table::Predictions, Position};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyDict};
pub type RawMove = (u8, u8, Option<u8>);

#[pyclass(frozen)]
pub struct Packed {
    pub moves: Vec<(RawMove, f64)>,
    pub value: f64,
}

#[pymethods]
impl Packed {
    fn unpack<'py>(
        &self,
        py: Python<'py>,
        factory: &Bound<'py, PyAny>,
    ) -> PyResult<(Bound<'py, PyDict>, f64)> {
        let dict = PyDict::new(py);
        for &(mv, p) in &self.moves {
            dict.set_item(factory.call1(mv)?, p)?;
        }
        Ok((dict, self.value))
    }
}

fn index((from, to, p): RawMove) -> usize {
    (p.unwrap_or(0) as usize * 64 + from as usize) * 64 + to as usize
}
#[pyclass(frozen)]
pub struct Policy {
    mapping: Vec<usize>,
}

#[pymethods]
impl Policy {
    #[new]
    fn new(entries: Vec<(RawMove, usize)>) -> PyResult<Self> {
        let mut mapping = vec![usize::MAX; 6 * 4096];
        for (mv, id) in entries {
            if mv.0 >= 64 || mv.1 >= 64 || mv.2.unwrap_or(0) > 5 {
                return Err(PyValueError::new_err("Invalid move mapping"));
            }
            mapping[index(mv)] = id;
        }
        Ok(Self { mapping })
    }

    fn store(
        &self,
        py: Python<'_>,
        mut table: PyRefMut<'_, Predictions>,
        keys: Vec<Position>,
        logits: &Bound<'_, PyAny>,
        values: Vec<f64>,
        task: Option<PyRef<'_, crate::workers::LeafBatch>>,
    ) -> PyResult<()> {
        let n = keys.len();
        let bytes = logits
            .downcast::<pyo3::types::PyBytes>()
            .ok()
            .map(|b| b.as_bytes());
        #[cfg(feature = "buffer")]
        let view = if bytes.is_none() {
            Some(pyo3::buffer::PyBuffer::<f32>::get(logits)?)
        } else {
            None
        };
        #[cfg(feature = "buffer")]
        let floats = match &view {
            Some(buf) => Some(
                buf.as_slice(py)
                    .ok_or_else(|| PyValueError::new_err("Expected contiguous logits"))?,
            ),
            None => None,
        };
        let size = bytes.map_or(0, |b| b.len());
        #[cfg(feature = "buffer")]
        let size = floats.map_or(size, |data| data.len() * 4);
        if n == 0 || size == 0 || values.len() != n || size % (4 * n) != 0 {
            return Err(PyValueError::new_err("Invalid prediction shape"));
        }
        let width = size / n;
        let read = |offset: usize| {
            #[cfg(feature = "buffer")]
            if let Some(data) = floats {
                return data[offset / 4].get();
            }
            f32::from_ne_bytes(bytes.unwrap()[offset..offset + 4].try_into().unwrap())
        };
        let mut ready = if let Some(batch) = task {
            Some(batch.take(py)?.into_iter().flatten())
        } else {
            None
        };
        for (i, key) in keys.into_iter().enumerate() {
            let legal = match &mut ready {
                Some(it) => it.next().flatten(),
                None => build(key).map(|b| generate(&b, key.10)),
            }
            .ok_or_else(|| PyValueError::new_err("Invalid native policy position"))?;
            let mut peak = f64::NEG_INFINITY;
            let mut moves: Vec<_> = legal
                .into_iter()
                .map(|mv| {
                    let j = self.mapping[index(mv)];
                    let mut v = f64::NEG_INFINITY;
                    if j < width / 4 {
                        let offset = i * width + 4 * j;
                        let raw = read(offset);
                        if raw.is_finite() {
                            v = raw as f64;
                        }
                    }
                    peak = peak.max(v);
                    (mv, v)
                })
                .collect();
            if peak.is_finite() {
                let mut sum = 0.;
                for (_, p) in &mut moves {
                    *p = (*p - peak).exp();
                    sum += *p;
                }
                for (_, p) in &mut moves {
                    *p = (*p / sum) as f32 as f64;
                }
            } else if !moves.is_empty() {
                let uniform = 1. / moves.len() as f64;
                for (_, p) in &mut moves {
                    *p = uniform;
                }
            }
            table.put(
                key,
                Py::new(
                    py,
                    Packed {
                        moves,
                        value: values[i],
                    },
                )?
                .into_any(),
            );
        }
        Ok(())
    }
}
