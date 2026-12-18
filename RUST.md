# ScanStudio 2 para Windows x64 · versión preliminar

Esta edición de escritorio se compila desde `src/` con Rust. El ejecutable no necesita Python. Para las funciones aún en migración se conserva la edición 1.4.5 en la rama main. Las dos bibliotecas están separadas.

## Primer uso

1. Descargue **ScanStudio.exe** de la versión preliminar de GitHub. Es un binario sin firma. Compruebe su SHA-256 con `Get-FileHash .\ScanStudio.exe` y compárelo con el publicado. Requiere Windows 10/11 x64 y OpenGL compatible con eframe.
2. Elija **Probar sin escáner**. Aparecerán dos fotos simuladas en el lote. En **OCR y salida** puede guardarlas o crear un PDF con ambas.
3. Para el equipo real, instale el controlador de Epson y compruebe que Windows detecta el V39 II. Desmarque **Usar simulador**, seleccione un perfil y pulse **Escanear**. La captura usa Windows.Devices.Scanners sobre WIA. Si el controlador no ofrece la resolución solicitada, la aplicación indica la disponible.
4. Ajuste el orden con **Subir** y **Bajar**. Los perfiles cargan ajustes que se confirman en **Editar**. **Encuadre** permite girar, recortar y separar páginas. Las herramientas de separación sobre imágenes importadas añaden resultados al final del lote. Quite las páginas sobrantes antes de exportar.
5. En **OCR y salida** elija idioma, lea una página o el lote y revise el texto. Windows necesita el paquete de idioma OCR instalado. Tesseract es opcional y requiere los modelos elegidos, por ejemplo spa, eng o spa_old. Las ediciones de píxeles invalidan el texto OCR. Exporte antes cualquier corrección manual que quiera preservar.
6. Para convertir el lote elija una carpeta sin archivos ScanStudio-0001, etc. La conversión no sobrescribe resultados existentes. La exportación individual usa un archivo temporal en el mismo directorio y solicita confirmación para sustituir el destino.

## Datos y límites

Las páginas y sus versiones PNG se guardan localmente en `%LOCALAPPDATA%\ScanStudio-Rust`, con el orden, datos, texto OCR y preferencias en `library.json`. Haga una copia de la carpeta completa con la aplicación cerrada. **Quitar** saca una página del índice y deja su copia local. Las versiones antiguas ocupan espacio hasta que se eliminen manualmente. Las operaciones de lote pueden completarse parcialmente si falla una página. Los archivos de origen se mantienen independientes.

| Lote | Implementado | Pendiente frente a Python |
|---|---|---|
| 1 · Captura | Perfiles, zonas, estimaciones, validación, simulador y captura nativa de Windows | Prueba física, Epson directo, TWAIN, reanudar transferencias, color rápido y selección de 48 bits en el equipo |
| 2 · Procesamiento | Niveles, referencia de color, brillo, contraste, gamma, saturación, vista previa, filtro de polvo, umbral adaptativo, enderezado de texto, lomo, recorte y separación | Restauración avanzada, dewarping, detección de páginas giradas, unión SIFT/ECC, trabajo por bloques |
| 3 · Archivo | Biblioteca, búsqueda, deshacer, importación de carpetas, TIFF multipágina, PDF, OCR de Windows y Tesseract, exportación PNG, TIFF LZW, JPG, TXT y PDF | Catálogo de personas y series, OCR combinado con Paddle, G4, OCRmyPDF, gestión ICC y otros formatos especiales |
| 4 · Escritorio | Interfaz en español, temas, arrastrar archivos, operaciones en segundo plano y binario x64 | Paridad con los asistentes avanzados y validación en Windows real |

- Máximo de 150 millones de píxeles por imagen. En alta resolución elija una selección pequeña. A 4800 ppp el cristal completo supera el límite. La memoria intermedia puede ser varias veces mayor que el tamaño de captura.
- Para varias fotos use fondo liso, deje espacio entre ellas y libre la esquina superior izquierda. Para libros coloque el lomo vertical cerca del centro. Para unir fotos alinee las tomas sin rotación, con igual altura (igual ancho si son verticales) y solapamiento visible. Cero activa la estimación automática.
- El valor de ppp de captura se usa al importar. Revíselo en cada página antes de imprimir. Los PDF se rasterizan al importar. La salida PDF utiliza JPEG de 8 bits y texto invisible con posición aproximada por línea en alfabeto latino. Para conservar precisión elija PNG o TIFF de 16 bits si la fuente lo permite. Revise cualquier edición antes de descartar los originales.

## Compilar y verificar

Con Rust 1.91.1 y herramientas de compilación para Windows x64, desde la raíz del repositorio:

```powershell
cargo test --locked
cargo build --locked --release
Copy-Item target\release\scanstudio.exe ScanStudio.exe
Start-Process .\ScanStudio.exe -ArgumentList '--self-test prueba-nueva' -Wait
Get-Content prueba-nueva\OK.txt
```

La carpeta de prueba debe ser nueva. La prueba genera dos fotografías simuladas, recupera la biblioteca, convierte a JPEG y TIFF y verifica el número de páginas del PDF. Para compilación cruzada en Linux use MinGW-w64, `rustup target add x86_64-pc-windows-gnu` y `cargo build --locked --release --target x86_64-pc-windows-gnu`. El archivo queda en `target/x86_64-pc-windows-gnu/release/scanstudio.exe`.
