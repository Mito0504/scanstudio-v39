//! Activar CCITT Group 4 únicamente para imágenes de 8 bits que ya sean binarias.
use anyhow::Result;
use fax::{Color, VecWriter, encoder::Encoder};
use image::DynamicImage;
use std::fs::File;
use tiff::{
    encoder::{Rational, TiffEncoder},
    tags::Tag,
};

pub fn encode(im: &DynamicImage) -> Option<Vec<u8>> {
    // El codificador calcula diferencias en i16 y sumas de coordenadas en u16.
    if im.width() > 32767 {
        return None;
    }
    let channels = match im.color() {
        image::ColorType::Rgb8 => 3,
        image::ColorType::L8 => 1,
        _ => return None,
    };
    let raw = im.as_bytes();
    if !raw
        .chunks_exact(channels)
        .all(|p| matches!(p[0], 0 | 255) && p.iter().all(|&v| v == p[0]))
    {
        return None;
    }
    let mut enc = Encoder::new(VecWriter::new());
    for line in raw.chunks_exact(im.width() as usize * channels) {
        let colors = line
            .iter()
            .step_by(channels)
            .map(|v| if *v == 0 { Color::Black } else { Color::White });
        enc.encode_line(colors, im.width() as u16).unwrap();
    }
    Some(enc.finish().unwrap().finish())
}
pub fn tiff(
    out: &mut File,
    data: &[u8],
    w: u32,
    h: u32,
    dpi: u32,
    description: &str,
    xmp: &str,
) -> Result<()> {
    let mut enc = TiffEncoder::new(out)?;
    let mut dir = enc.image_directory()?;
    let start = dir.write_data(data)?;
    dir.write_tag(Tag::Unknown(700), xmp.as_bytes())?;
    dir.write_tag(Tag::ImageWidth, w)?;
    dir.write_tag(Tag::ImageLength, h)?;
    dir.write_tag(Tag::BitsPerSample, 1u16)?;
    dir.write_tag(Tag::Compression, 4u16)?;
    dir.write_tag(Tag::PhotometricInterpretation, 0u16)?;
    dir.write_tag(Tag::ImageDescription, description)?;
    dir.write_tag(Tag::StripOffsets, u32::try_from(start)?)?;
    dir.write_tag(Tag::SamplesPerPixel, 1u16)?;
    dir.write_tag(Tag::RowsPerStrip, h)?;
    dir.write_tag(Tag::StripByteCounts, u32::try_from(data.len())?)?;
    dir.write_tag(Tag::ResolutionUnit, 2u16)?;
    for tag in [Tag::XResolution, Tag::YResolution] {
        dir.write_tag(tag, Rational { n: dpi, d: 1 })?;
    }
    dir.finish()?;
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn odd_width() -> Result<()> {
        let im = DynamicImage::ImageLuma8(image::GrayImage::from_fn(303, 60, |x, y| {
            image::Luma([if (x / 8 + y / 7) % 2 == 1 { 255 } else { 0 }])
        }));
        let mut file = tempfile::NamedTempFile::with_suffix(".tif")?;
        let data = encode(&im).unwrap();
        tiff(file.as_file_mut(), &data, 303, 60, 300, "test", "test")?;
        let loaded = crate::files::read(file.path())?;
        assert_eq!(loaded.to_luma8().as_raw(), im.to_luma8().as_raw());
        Ok(())
    }
    #[test]
    fn keep_color() {
        let mut im = DynamicImage::new_rgb8(7, 9);
        im.as_mut_rgb8().unwrap()[(6, 8)] = image::Rgb([0, 0, 255]);
        assert!(encode(&im).is_none());
    }
}
