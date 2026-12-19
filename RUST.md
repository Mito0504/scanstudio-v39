# ScanStudio 2.0.0-beta.2 para Windows x64

[Descarga de la beta y suma SHA-256](https://github.com/Mito0504/scanstudio-v39/releases/tag/v2.0.0-beta.2) · [Código Rust](src/) · [Origen y licencias de los modelos](assets/ai/README.md)

## Primer uso

1. Guarde **ScanStudio.exe** y **SHA256SUMS.txt** en la misma carpeta. El ejecutable está sin firmar. Desde PowerShell, compruebe que el valor de `(Get-FileHash .\ScanStudio.exe -Algorithm SHA256).Hash` coincide con el publicado.
2. Abra el programa en Windows 10 u 11 x64 con un controlador de gráficos compatible con OpenGL. La aplicación y los modelos incluidos funcionan sin Python. RTen ejecuta los modelos desde el propio programa. No se requiere instalar un motor de inferencia.
3. Seleccione **Probar sin escáner** para obtener dos fotos simuladas. En **OCR y salida** guarde una imagen o genere un PDF de todo el lote.
4. Para usar el V39 II, instale Epson Scan 2 x64, desactive el simulador, cargue un perfil y compruebe el controlador. Empiece con una selección pequeña a 300 ppp. Los ajustes del perfil se confirman en **Editar**.
5. Haga una copia de la biblioteca antes de cambiar de versión. Las versiones de Rust comparten la carpeta `%LOCALAPPDATA%\ScanStudio-Rust`. La biblioteca de Python está separada.

## Captura y recuperación

| Modo | Uso |
|---|---|
| Windows WIA | Captura estándar mediante la API de escáneres de Windows. La aplicación comprueba la resolución ofrecida. |
| TWAIN x64 | Requiere TWAIN DSM de 64 bits en System32 y la fuente de Epson de 64 bits. Algunos perfiles solicitan 16 bits por canal. Si el controlador solo admite 8, desactive la opción. |
| Epson directo | Experimental. Requiere la biblioteca de Epson Scan 2 x64 6.7.92 en su carpeta predeterminada. Usa 300, 600, 1200, 2400 o 4800 ppp nativos y ajusta la imagen a la resolución elegida. Para otra versión seleccione TWAIN o WIA. |
| Color rápido | Disponible en color desde 600 ppp. Combina el detalle en gris con una pasada en color a menor resolución. No mueva el original. Si falla el color, se conserva la parte disponible en gris y hay que repetir la toma. |

TWAIN y Epson directo se ejecutan en un proceso separado. Si se interrumpe la transferencia, revise la página **INCOMPLETO**. Cuando se hayan recuperado filas útiles, el botón **Continuar toma incompleta** permite capturar lo que falta. Compruebe la unión antes de editar. Las ediciones invalidan la reanudación de esa página.

### Imágenes grandes

- Para más de 150 MP o cuando el ancho supera el límite del controlador, use **Guardar o continuar por zonas**. Elija un PNG o TIFF nuevo. Reserve el espacio indicado para las zonas y la salida. El TIFF por franjas se guarda sin compresión y usa BigTIFF si se acerca al límite de TIFF clásico.
- Pulse **Pausar tras esta zona** para interrumpir la captura. No borre la carpeta contigua con sufijo `.scanstudio`. Para continuar, seleccione los mismos ajustes y el mismo destino sin mover el original. Se reutilizan las zonas terminadas. La carpeta temporal se retira cuando se completa el archivo.
- El lote muestra una **vista reducida**. Conserve el archivo original en su ruta. Los botones habituales de exportación usan la vista. En **Editar → Procesar original completo** indique un nombre nuevo terminado en `.png`, `.tiff` o `.pdf`. Se aplican los ajustes actuales al original. PNG y TIFF preservan 8 o 16 bits por canal. El PDF grande usa franjas JPEG de 8 bits sin OCR.
- La lectura por franjas admite PNG RGB sin entrelazar y TIFF RGB de una página organizado en franjas. Desactive giro, enderezado, corrección de renglones, lomo y umbral adaptativo para este modo. La captura por zonas guarda la selección sin dividirla automáticamente en páginas.

## Edición, archivo y búsqueda

- **Encuadre** permite marcar un recorte arrastrando sobre la vista o introducir sus coordenadas. Para separar un libro con lomo vertical cercano al centro use la detección automática. La separación manual admite un lomo horizontal y una posición en porcentaje. **Orientar por texto** compara cuatro giros con PaddleOCR y requiere una lectura concluyente. Para corregir líneas curvas en una página separada use **Editar → Corregir renglones curvos**.
- Para separar fotografías deje huecos y use un fondo uniforme. La unión de dos tomas admite desplazamiento, giros pequeños y ajuste de exposición. Use la misma resolución y un solapamiento de 30 a 50 % con detalle visible. Las herramientas de separación y unión añaden páginas al lote. Compruebe su orden antes de exportar.
- Importe archivos o arrastre carpetas. **Incluir subcarpetas** omite la biblioteca interna, las carpetas Originales y las zonas temporales. Se admiten GIF y TIFF de varias páginas. Los PDF se rasterizan en Windows a la resolución elegida. Revise los ppp antes de imprimir.
- Para recuperar una serie de Python elija **Capturar → Importar serie de ScanStudio 1.x** y seleccione `%LOCALAPPDATA%\ScanStudio\serie_en_curso\serie.json`. Se copian las imágenes en orden, su resolución y sus datos de archivo. Se omiten identificadores repetidos. Los ajustes pendientes y rutas de guardado de Python quedan en la serie original.
- El nombre de serie permite filtrar y exportar un PDF por serie. PNG, TIFF, JPEG y PDF ordinarios incorporan XMP. Los PDF toman los datos de la primera página. Las salidas RGB ordinarias de estos formatos se etiquetan con sRGB. La aplicación no transforma perfiles de entrada arbitrarios.
- **Vigilar carpeta** está en Capturar. Elija una carpeta de entrada distinta de la biblioteca y de la carpeta de salida. Solo se importan los archivos nuevos o modificados durante esta sesión, sin recorrer subcarpetas. La aplicación espera dos lecturas consecutivas con el mismo tamaño y fecha. Para archivos que tardan en copiarse, termine la copia con un nombre temporal y cambie la extensión al final. Detener la vigilancia no mueve ni elimina originales.
- **OCR y salida** usa PaddleOCR latino con RTen de forma predeterminada. **Texto desvaído** añade una segunda lectura con contraste ajustado. Las opciones Windows y PaddleOCR + Windows usan el idioma OCR instalado en el sistema. Revise las tildes antes de exportar. Las correcciones manuales se colocan por líneas. Editar píxeles invalida el texto de la versión anterior.
- **Generar texto al crear el PDF** reconoce cada página con el motor seleccionado y coloca el texto sobre la imagen en el mismo proceso. Los cambios manuales de la biblioteca quedan intactos. Para exportar las correcciones ya guardadas deje la opción desactivada. Esta beta sustituye las llamadas a Tesseract y OCRmyPDF. Las configuraciones propias de esas herramientas, incluido el modelo especializado de español antiguo, ya no aparecen en el menú.
- **Personas** analiza solo al pulsar el botón. YuNet y SFace funcionan localmente. Los rectángulos, vectores y nombres se almacenan en `library.json`. Verifique las sugerencias antes de aceptarlas. **Borrar análisis del lote** elimina los datos faciales de la biblioteca activa. Los nombres copiados a metadatos y los archivos ya exportados permanecen.
- **Convertir lote** guarda PNG, TIFF, JPG, WebP o TXT con numeración sin sobrescribir. WebP usa 8 bits sin pérdida y admite hasta 16 383 píxeles por lado. El PDF ordinario usa JPEG o CCITT G4. TIFF y PDF usan G4 para documentos de 8 bits estrictamente blancos y negros, sin transparencia, de hasta 32 767 píxeles de ancho.
- Para respaldar la biblioteca cierre la aplicación y copie toda la carpeta de Rust junto con los originales grandes vinculados. **Quitar** retira una página del índice y deja su imagen local. Las versiones antiguas ocupan espacio. Si se interrumpe un lote pueden quedar páginas ya procesadas.

## Diferencias con la edición Python

Se mantiene [1.4.5](https://github.com/Mito0504/scanstudio-v39/releases/tag/v1.4.5) como versión estable. La beta respeta el ancho del controlador y divide las capturas en zonas. No modifica la biblioteca de Epson para realizar una sola pasada a 4800 ppp. El máximo seleccionable es 4800 ppp. La unión emplea correlación multiescala en lugar de SIFT y ECC. Difieren la vista durante la transferencia, la gestión de colas y el procesamiento automático de carpetas. Los formatos especializados como JPEG 2000, JXL y HEIC quedan fuera de esta beta.

## Compilación y pruebas

Con Rust 1.91.1 y herramientas de compilación de Windows x64, desde la raíz del repositorio, use una carpeta nueva para la prueba.

```powershell
cargo test --locked
cargo build --release --locked
Copy-Item target\release\scanstudio.exe ScanStudio.exe
Start-Process .\ScanStudio.exe -ArgumentList '--self-test prueba-nueva' -Wait
Get-Content prueba-nueva\OK.txt
```

Para compilación cruzada en Linux instale MinGW-w64, ejecute `rustup target add x86_64-pc-windows-gnu` y luego `cargo build --locked --release --target x86_64-pc-windows-gnu`. El ejecutable queda en `target/x86_64-pc-windows-gnu/release/scanstudio.exe`.

Para crear un PDF nuevo con texto seleccionable desde imágenes a 300 ppp, use rutas sin espacios en este ejemplo. La aplicación acepta varias imágenes en orden y conserva los originales.

```powershell
Start-Process .\ScanStudio.exe -ArgumentList '--ocr-pdf salida.pdf pagina1.png pagina2.jpg' -Wait
```

Las pruebas de Rust comprueban captura simulada, filas interrumpidas, recuperación de zonas, precisión de 16 bits, geometría, biblioteca, OCR, exportaciones y PDF. En Windows real falta validar el V39 II físico y las funciones WinRT.

### Resultados de la beta 2

Pasaron 34 pruebas en Linux y Clippy para Linux y Windows x64 con las advertencias tratadas como errores. En Wine se comprobaron la interfaz, el autodiagnóstico y las transferencias simuladas de Epson directo y TWAIN a 8 y 16 bits por canal. Las muestras de OCR y detección facial coincidieron con las de la beta anterior. Poppler extrajo las dos líneas de texto en español del PDF del autodiagnóstico y renderizó el PDF de 167 MP. El registro de carga de bibliotecas del autodiagnóstico no mostró Python ni ONNX Runtime. La verificación con fuentes simuladas no mide el rendimiento del equipo físico.
