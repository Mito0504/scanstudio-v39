# ScanStudio 2 para Windows x64 · 2.0.0-alpha.2

Esta edición de escritorio se compila desde `src/` con Rust. El ejecutable no necesita Python. Para las funciones aún en migración se conserva la edición 1.4.5 en la rama main. Las dos bibliotecas están separadas.

## Primer uso

1. Descargue **ScanStudio.exe** de la versión preliminar de GitHub. Es un binario sin firma. Compruebe su SHA-256 con `Get-FileHash .\ScanStudio.exe` y compárelo con el publicado. Requiere Windows 10/11 x64 y OpenGL compatible con eframe.
2. Elija **Probar sin escáner**. Aparecerán dos fotos simuladas en el lote. En **OCR y salida** puede guardarlas o crear un PDF con ambas.
3. Para el equipo real, instale el controlador de Epson y compruebe que Windows detecta el V39 II. Desmarque **Usar simulador**, seleccione un perfil y pulse **Escanear**. Elija WIA para captura estándar o TWAIN x64 para pedir 16 bits por canal. Los perfiles Archivo, Restaurar foto y Ampliación seleccionan TWAIN automáticamente.
4. Ajuste el orden con **Subir** y **Bajar**. Los perfiles cargan ajustes que se confirman en **Editar**. **Encuadre** permite girar, recortar y separar páginas. Las herramientas de separación sobre imágenes importadas añaden resultados al final del lote. Quite las páginas sobrantes antes de exportar.
5. En **OCR y salida** elija idioma, lea una página o el lote y revise el texto. Windows necesita el paquete de idioma OCR instalado. Tesseract es opcional y requiere los modelos elegidos, por ejemplo spa, eng o spa_old. Las ediciones de píxeles invalidan el texto OCR. Exporte antes cualquier corrección manual que quiera preservar.
6. Para convertir el lote elija una carpeta sin archivos ScanStudio-0001, etc. La conversión no sobrescribe resultados existentes. La exportación individual usa un archivo temporal en el mismo directorio y solicita confirmación para sustituir el destino.

## Novedades y uso

- **TWAIN x64 experimental.** Requiere TWAIN DSM de 64 bits instalado en System32 y la fuente de Epson Scan 2 de 64 bits. La app valida la profundidad, el área y la resolución devueltas por el controlador. Si el equipo rechaza 48 bits, desmarque la opción o cambie a WIA. La captura se ejecuta en un proceso separado. A los 180 segundos sin datos se detiene el proceso. Si hay filas completas dentro de la selección se añaden al lote como INCOMPLETO. Revise la toma antes de volver a escanear. Esta edición no reanuda el carro en la fila interrumpida.
- **Fotografías.** Varias fotos corrige inclinaciones de hasta 25° cuando detecta un contorno claro. Para componer dos tomas elija Encuadre → Corregir giro y exposición → Unir con la siguiente. Use la misma resolución, giros pequeños, 30–50 % de solapamiento y una zona común con detalle. El algoritmo estima rotación y traslación por correlación a varias escalas. La corrección de exposición es global. Los márgenes sin datos se rellenan en blanco.
- **OCR combinado.** La lectura principal fija el orden y las posiciones. Se comparan las palabras por ubicación, votos y confianza usando Tesseract en el idioma elegido, Tesseract con inglés y el OCR disponible de Windows. El panel muestra las lecturas utilizadas. Si sólo está disponible un motor se conserva su lectura. Revise las tildes. Al corregir el texto manualmente se descartan las coordenadas y el PDF lo coloca por líneas.
- **Series.** Escriba un nombre de serie en Capturar antes de añadir páginas o edítelo en OCR y salida → Serie, personas y otros datos. El botón PDF de esta serie exporta únicamente las páginas con ese nombre, en el orden del lote. El buscador incluye los campos del archivo. Al exportar se incrusta XMP en PNG, TIFF, JPEG y PDF. El PDF toma los datos de la primera página.
- **Importación de 1.4.5.** En Capturar → Importar serie de Python elija `%LOCALAPPDATA%\ScanStudio\serie_en_curso\serie.json`. Se copian las imágenes PNG originales en orden, resolución y datos de archivo. Se omiten los identificadores ya presentes. Los ajustes de edición sin aplicar y las rutas de guardado de Python no se transfieren. La serie original sigue intacta. Guarde una copia de su biblioteca antes de cambiar de versión.

## Datos y límites

Las páginas y sus versiones PNG se guardan localmente en `%LOCALAPPDATA%\ScanStudio-Rust`, con el orden, datos, texto OCR y preferencias en `library.json`. Haga una copia de la carpeta completa con la aplicación cerrada. **Quitar** saca una página del índice y deja su copia local. Las versiones antiguas ocupan espacio hasta que se eliminen manualmente. Las operaciones de lote pueden completarse parcialmente si falla una página. Los archivos de origen se mantienen independientes.

| Lote | Implementado | Pendiente frente a Python |
|---|---|---|
| 1 · Captura | Perfiles, zonas, estimaciones, validación, simulador, WIA, TWAIN x64, solicitud RGB de 48 bits y rescate parcial | Prueba física, Epson directo, reanudación y color rápido |
| 2 · Procesamiento | Niveles, referencia de color, brillo, contraste, gamma, saturación, vista previa, filtro de polvo, umbral adaptativo, enderezado de texto, lomo, recorte, separación y unión con giro | Restauración avanzada, dewarping, detección de páginas giradas, unión SIFT/ECC, trabajo por bloques |
| 3 · Archivo | Biblioteca, búsqueda, deshacer, importación de carpetas, TIFF multipágina, PDF, series, XMP, OCR combinado de Windows y Tesseract, PNG, TIFF LZW/G4, JPG, TXT y PDF | Reconocimiento facial, PaddleOCR, OCRmyPDF, gestión ICC y formatos especiales |
| 4 · Escritorio | Interfaz en español, temas, arrastrar archivos, operaciones en segundo plano y binario x64 | Paridad con los asistentes avanzados y validación en Windows real |

- Máximo de 150 millones de píxeles por imagen. En alta resolución elija una selección pequeña. A 4800 ppp el cristal completo supera el límite. TWAIN admite un ancho máximo de 31 200 píxeles y puede requerir ampliar selecciones menores de una pulgada. La memoria intermedia puede ser varias veces mayor que el tamaño de captura.
- Para varias fotos use fondo liso, deje espacio entre ellas y libre la esquina superior izquierda. Para libros coloque el lomo vertical cerca del centro. Para unir fotos sin la corrección de giro alinee las tomas sin rotación, con igual altura (igual ancho si son verticales) y solapamiento visible. Cero activa la estimación automática.
- El valor de ppp de captura se usa al importar. Revíselo en cada página antes de imprimir. Los PDF se rasterizan al importar. El PDF usa JPEG de 8 bits y texto invisible en alfabeto latino. PDF y TIFF usan CCITT G4 de un bit sin pérdida cuando los píxeles son sólo negros o blancos, la entrada es de 8 bits sin transparencia y el ancho no supera 32 767 px. Para conservar precisión elija PNG o TIFF de 16 bits si la fuente lo permite. Revise cualquier edición antes de descartar los originales.

## Compilar y verificar

Con Rust 1.91.1 y herramientas de compilación para Windows x64, desde la raíz del repositorio:

```powershell
cargo test --locked
cargo build --locked --release
Copy-Item target\release\scanstudio.exe ScanStudio.exe
Start-Process .\ScanStudio.exe -ArgumentList '--self-test prueba-nueva' -Wait
Get-Content prueba-nueva\OK.txt
```

La carpeta de prueba debe ser nueva. La prueba genera dos fotografías simuladas, recupera la biblioteca, convierte a JPEG y TIFF y verifica el número de páginas del PDF, el texto seleccionable y la equivalencia del TIFF G4. Para compilación cruzada en Linux use MinGW-w64, `rustup target add x86_64-pc-windows-gnu` y `cargo build --locked --release --target x86_64-pc-windows-gnu`. El archivo queda en `target/x86_64-pc-windows-gnu/release/scanstudio.exe`.

## Verificación de esta compilación

Pasaron 22 pruebas de Rust en Linux. En Wine se comprobó que el ejecutable x64 abre la biblioteca de la versión preliminar anterior y que recibe datos de una fuente TWAIN simulada en bloques con relleno. La imagen recuperada de la biblioteca tenía 16 bits por canal. El PDF de prueba se verificó con Poppler. La captura, el OCR y la importación de PDF en Windows con el controlador físico siguen pendientes de validación.
