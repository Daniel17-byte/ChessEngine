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

// Adjacent leaves often share an ancestor. Carry the last feature planes of
// each side separately, changing only squares in the symmetric difference.
#[pyfunction]
pub fn encode_delta(py: Python<'_>, positions: Vec<Position>) -> PyResult<Bound<'_, PyByteArray>> {
    PyByteArray::new_with(py, positions.len() * STRIDE, |buffer| {
        let mut previous = [None::<(usize, [u64; 18])>; 2];
        for (i, (p, n, b, r, q, k, w, d, turn, rights, ep)) in positions.into_iter().enumerate() {
            let mut masks = [0; 18];
            for (color, occupied) in [w, d].into_iter().enumerate() {
                for (j, pieces) in [p, n, b, r, q, k].into_iter().enumerate() {
                    masks[color * 6 + j] = pieces & occupied;
                }
            }
            for (j, set) in [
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
                    masks[12 + j] = u64::MAX;
                }
            }
            if let Some(s) = ep {
                if s >= 64 {
                    return Err(PyValueError::new_err("Invalid en passant square"));
                }
                masks[17] = 1u64 << s;
            }
            let start = i * STRIDE;
            let old = if let Some((offset, old)) = previous[turn as usize] {
                buffer.copy_within(offset..offset + STRIDE, start);
                old
            } else {
                [0; 18]
            };
            for (j, &mask) in masks.iter().enumerate() {
                let mut changed = old[j] ^ mask;
                while changed != 0 {
                    let bit = changed.trailing_zeros() as usize;
                    let at = start + j * 256 + bit * 4;
                    buffer[at..at + 4].copy_from_slice(if mask & (1 << bit) != 0 {
                        &ONE
                    } else {
                        &[0; 4]
                    });
                    changed &= changed - 1;
                }
            }
            previous[turn as usize] = Some((start, masks));
        }
        Ok(())
    })
}
