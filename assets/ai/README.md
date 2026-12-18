# Componentes redistribuidos

- ONNX Runtime 1.22.1 x64, Microsoft. `onnxruntime.bin` es el archivo sin modificar `onnxruntime/capi/onnxruntime.dll` de [la rueda oficial de PyPI para Windows amd64](https://pypi.org/project/onnxruntime/1.22.1/). Consulte LICENSE y ThirdPartyNotices.txt.
- [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) PP-OCRv5, Apache 2.0. Conversiones ONNX del [catálogo de RapidOCR v3.10.0](https://www.modelscope.cn/models/RapidAI/RapidOCR), archivos onnx/PP-OCRv5/det/ch_PP-OCRv5_det_mobile.onnx y onnx/PP-OCRv5/rec/latin_PP-OCRv5_rec_mobile.onnx. Los SHA-256 coinciden con default_models.yaml de RapidOCR 3.10.1.
- Los modelos incluidos en scanstudio/models provienen de [OpenCV Zoo](https://github.com/opencv/opencv_zoo/tree/main/models). Se incluyen las licencias respectivas de YuNet y SFace.

La inferencia se implementa en Rust. No se ejecuta código Python ni se descargan modelos al iniciar la aplicación.
