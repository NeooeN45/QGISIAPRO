//! Binary experiment protocol: records of two little-endian f64 band samples
//! on stdin; one little-endian f64 cell per input record on stdout.
use gsie_spatial_rust_poc::normalized_difference;
use std::io::{self, Read, Write};

const MAX_INPUT_BYTES: usize = 64 * 1024 * 1024;

fn convert(input: &[u8]) -> io::Result<Vec<u8>> {
    if input.len() > MAX_INPUT_BYTES {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "input exceeds 64 MiB",
        ));
    }
    if input.len() % 16 != 0 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "truncated band pair",
        ));
    }

    let mut result = Vec::with_capacity(input.len() / 2);
    for pair in input.chunks_exact(16) {
        let first = f64::from_le_bytes(pair[..8].try_into().expect("8-byte slice"));
        let second = f64::from_le_bytes(pair[8..].try_into().expect("8-byte slice"));
        result.extend_from_slice(&normalized_difference(first, second).to_le_bytes());
    }
    Ok(result)
}

fn run() -> io::Result<()> {
    let mut input = Vec::new();
    io::stdin()
        .lock()
        .take((MAX_INPUT_BYTES + 1) as u64)
        .read_to_end(&mut input)?;
    let result = convert(&input)?;
    io::stdout().lock().write_all(&result)
}

fn main() -> std::process::ExitCode {
    match run() {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("gsie-spatial-rust-poc: {error}");
            std::process::ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn protocol_preserves_binary_record_order() {
        let input: Vec<u8> = [1.0_f64, 0.0, 0.0, 1.0]
            .iter()
            .flat_map(|x| x.to_le_bytes())
            .collect();
        let output = convert(&input).unwrap();
        let first = f64::from_le_bytes(output[..8].try_into().unwrap());
        let second = f64::from_le_bytes(output[8..].try_into().unwrap());
        assert_eq!((first, second), (1.0, -1.0));
    }

    #[test]
    fn empty_input_is_supported() {
        assert!(convert(&[]).unwrap().is_empty());
    }

    #[test]
    fn malformed_input_is_rejected() {
        assert!(convert(&[0_u8; 15]).is_err());
    }
}
