# ScanStudio V39 · Rust 2.0.0-beta.2

[Descargar ScanStudio.exe para Windows x64 y verificar su SHA-256](https://github.com/Mito0504/scanstudio-v39/releases/tag/v2.0.0-beta.2) · [Guía de uso y pruebas](RUST.md)

Aplicación de escritorio para digitalizar, editar y clasificar documentos, libros y fotografías con el Epson Perfection V39 II. El código de la aplicación, las herramientas y las pruebas de esta rama están escritos en Rust. Se compila con Cargo. El ejecutable incluye los modelos de texto y rostros y los ejecuta localmente con RTen.

## Primeros pasos

1. Descargue el ejecutable de la publicación y compruebe su suma SHA-256. Esta beta está sin firma digital.
2. Abra **ScanStudio.exe** y elija **Probar sin escáner** o arrastre una imagen a la ventana. Para capturar desde el V39 II instale el controlador de Epson.
3. En **OCR y salida** elija **PaddleOCR latino · Rust**. Marque **Generar texto al crear el PDF** para obtener un documento con texto seleccionable en una sola operación.

Incluye WIA, TWAIN x64, Epson directo experimental, captura reanudable por zonas, edición de imágenes grandes, separación de originales, corrección de libros, archivo por series y vigilancia de una carpeta de entrada. Consulte los [requisitos y límites](RUST.md) antes de usar el equipo físico.

## Desarrollo

```powershell
cargo test --locked
cargo build --locked --release
Start-Process .\target\release\scanstudio.exe -ArgumentList '--self-test prueba-nueva' -Wait
Get-Content .\prueba-nueva\OK.txt
```

La prueba necesita una carpeta nueva. La aplicación usa las API de Windows y los controladores instalados para comunicarse con el equipo. Los modelos ONNX son datos. La aplicación no ejecuta Python, Tesseract ni OCRmyPDF y tampoco carga ONNX Runtime. [Procedencia y licencias de los modelos](assets/ai/README.md).

La [edición estable 1.4.5](https://github.com/Mito0504/scanstudio-v39/releases/tag/v1.4.5) se conserva por separado. La versión de Rust permite importar sus series. La [guía](RUST.md#diferencias-con-la-edición-python) describe las diferencias funcionales y las pruebas pendientes en Windows.
