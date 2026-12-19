# Modelos de inferencia

ScanStudio compila los cuatro archivos ONNX como datos de solo lectura. RTen ejecuta la inferencia en Rust. No se extrae ni se descarga un motor de inferencia. Las licencias de los modelos están en esta carpeta. Desde aquí se pueden verificar las copias incluidas con `sha256sum -c SHA256SUMS`.

- [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) PP-OCRv5, Apache 2.0. Conversiones ONNX del [catálogo de RapidOCR v3.10.0](https://www.modelscope.cn/models/RapidAI/RapidOCR), archivos onnx/PP-OCRv5/det/ch_PP-OCRv5_det_mobile.onnx y onnx/PP-OCRv5/rec/latin_PP-OCRv5_rec_mobile.onnx. Las sumas SHA-256 coinciden con default_models.yaml de RapidOCR 3.10.1.
- [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet), OpenCV Zoo, licencia MIT. Se incluye la revisión de marzo de 2023.
- [SFace](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface), OpenCV Zoo, Apache 2.0. Se usa el modelo de diciembre de 2021 de precisión completa. La copia incluida está adaptada para inferencia en RTen. El operador Dropout inactivo se expresa como Identity, los inicializadores pasan de entradas opcionales a constantes con información de tipo y los nombres de operadores se distinguen de los nombres de tensores. Los pesos se conservan.

## Reproducir SFace

El archivo original [face_recognition_sface_2021dec.onnx](https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx) tiene SHA-256 `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79`. Guárdelo como sface-original.onnx. Desde la raíz, ejecute lo siguiente solo si quiere reproducir la adaptación.

```powershell
rustc -O tools/prepare_sface.rs -o prepare_sface.exe
.\prepare_sface.exe sface-original.onnx sface-adapted.onnx
Get-FileHash sface-adapted.onnx
```

Compare el resultado con SHA256SUMS. Compilar la aplicación no requiere este paso.
