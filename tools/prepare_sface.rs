//! Reproducir el modelo de inferencia a partir del ONNX de OpenCV Zoo.
//! El nodo Dropout de opset antiguo (sin entrada de entrenamiento ni máscara)
//! pasa la entrada intacta en inferencia. Identity expresa la misma operación.
//! La nota va en NodeProto.doc_string. Ambos mensajes ocupan exactamente lo
//! mismo y se conservan pesos, formas, longitudes y nombres de entrada/salida.
fn main() -> std::io::Result<()> {
    let mut args = std::env::args_os().skip(1);
    let mut bytes = std::fs::read(args.next().expect("Falta el modelo original"))?;
    let old =
        b"\x1a\x08dropout5\x22\x07Dropout\x2a\x0f\x0a\x05ratio\x15\xcd\xcc\xcc\x3e\xa0\x01\x01";
    let new = b"\x1a\x08dropout5\x22\x08Identity\x32\x0einference only";
    let mut matches = bytes
        .windows(old.len())
        .enumerate()
        .filter(|(_, s)| *s == old);
    let (pos, _) = matches
        .next()
        .expect("Se requiere SFace 2021dec de OpenCV Zoo");
    assert!(matches.next().is_none());
    bytes[pos..pos + old.len()].copy_from_slice(new);
    // En esta revisión los inicializadores también se enumeran como entradas
    // opcionales. Mantener su información de tipo en GraphProto.value_info
    // (campo 13) para que RTen use las constantes y solo pida la imagen.
    let header = b"\x5a\x1e\x0a\x04data";
    let mut pos = bytes
        .windows(header.len())
        .rposition(|s| s == header)
        .expect("No se halló data")
        + 32;
    while bytes[pos] == 0x5a {
        let size = bytes[pos + 1] as usize;
        assert!(size < 128 && bytes[pos + 2] == 10);
        bytes[pos] = 0x6a;
        pos += size + 2;
    }
    assert!(bytes[pos..].starts_with(b"\x62\x16\x0a\x03fc1"));
    // RTen 0.24 comparte el espacio de nombres de operadores y tensores.
    // Cambiar únicamente NodeProto.name, nunca input, output o initializer.
    let mut graph = 3;
    let _len = length(&bytes, &mut graph);
    let mut counter = 0;
    while bytes[graph] == 10 {
        graph += 1;
        let size = length(&bytes, &mut graph);
        let end = graph + size;
        while graph < end {
            let tag = bytes[graph];
            graph += 1;
            assert_eq!(tag & 7, 2);
            let n = length(&bytes, &mut graph);
            if tag == 26 {
                let name = format!("@{:0width$}", counter, width = n - 1);
                bytes[graph..graph + n].copy_from_slice(name.as_bytes());
                counter += 1;
            }
            graph += n;
        }
    }
    std::fs::write(args.next().expect("Falta el destino"), bytes)
}

fn length(bytes: &[u8], pos: &mut usize) -> usize {
    let mut value = 0;
    for shift in (0..35).step_by(7) {
        let b = bytes[*pos];
        *pos += 1;
        value |= ((b & 127) as usize) << shift;
        if b < 128 {
            return value;
        }
    }
    panic!("Longitud ONNX inválida")
}
