//! Standard MCTS inputs, native-endian float32 in contiguous NCHW order.
use crate::Position;
use pyo3::{exceptions::PyValueError, prelude::*, types::PyByteArray};

const STRIDE: usize = 18 * 64 * 4;
const ONE: [u8; 4] = 1f32.to_ne_bytes();

#[pyfunction]
pub fn encode_batch(py: Python<'_>, positions: Vec<Position>) -> PyResult<Bound<'_, PyByteArray>> {
    PyByteArray::new_with(py, positions.len() * STRIDE, |buffer| {
        for (row, (p, n, b, r, q, k, white, black, turn, rights, ep)) in
            buffer.chunks_exact_mut(STRIDE).zip(positions)
        {
            for (color, occupied) in [white, black].into_iter().enumerate() {
                for (piece, mask) in [p, n, b, r, q, k].into_iter().enumerate() {
                    let mut bits = mask & occupied;
                    let offset = (color * 6 + piece) * 64;
                    while bits != 0 {
                        let i = 4 * (offset + bits.trailing_zeros() as usize);
                        row[i..i + 4].copy_from_slice(&ONE);
                        bits &= bits - 1;
                    }
                }
            }
            for (i, set) in [
                turn,
                rights & 128 != 0,
                rights & 1 != 0,
                rights & (1 << 63) != 0,
                rights & (1 << 56) != 0,
            ]
            .into_iter()
            .enumerate()
            {
                if set {
                    let start = (12 + i) * 256;
                    for square in row[start..start + 256].chunks_exact_mut(4) {
                        square.copy_from_slice(&ONE);
                    }
                }
            }
            if let Some(square) = ep {
                if square >= 64 {
                    return Err(PyValueError::new_err("Invalid en passant square"));
                }
                let i = 4 * (17 * 64 + square);
                row[i..i + 4].copy_from_slice(&ONE);
            }
        }
        Ok(())
    })
}
