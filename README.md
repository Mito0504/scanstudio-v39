# ScanStudio V39 · Rust 2.0.0-beta.1

**[Descargar ScanStudio.exe y su SHA-256 para Windows x64](https://github.com/Mito0504/scanstudio-v39/releases/tag/v2.0.0-beta.1)** · [Guía de uso, pruebas y compilación](RUST.md)

La aplicación de escritorio en Rust incluye simulador, WIA, TWAIN, Epson directo experimental, captura por zonas, edición, OCR y búsqueda local de rostros. El ejecutable incluye los modelos para trabajar sin conexión. Es una versión preliminar sin firma digital. Falta probar el V39 II físico en Windows.

La edición estable 1.4.5 sigue disponible en [main](https://github.com/Mito0504/scanstudio-v39/tree/main). Las instrucciones a partir de aquí corresponden a Python. Las diferencias con la beta se detallan en la [guía de Rust](RUST.md#diferencias-con-la-edición-python).

---

# ScanStudio V39 · edición Python 1.4.5

Escaneo profesional de documentos y fotografías para el **Epson Perfection V39 II** en Windows.

## Iniciar

Doble clic en `ScanStudio.bat`, o bien:

```powershell
python main.py
```

Dependencias: `pip install -r requirements.txt`.

## Menú principal

Al abrir, ScanStudio muestra un menú con las funciones: **Escanear**, **Escanear un libro**, **Varias fotos a la
vez**, **Foto grande por partes**, **Varias páginas a un PDF**, **Editar archivos**, **Importar una carpeta** y
**Convertir archivos**. El botón **«Inicio»** (Alt+Inicio) de la barra vuelve a él; se puede desactivar con «Mostrar
este menú al abrir ScanStudio».

## Guardar

- Al guardar se pueden escribir los **datos de archivo** (título, fecha, lugar, personas…): se incrustan en el mismo
  archivo, sin crear copias. Se puede desactivar la pregunta en el propio diálogo.
- Guardar otra vez una página **sin cambios** no crea otra copia.
- Si una página ya guardada se **modifica** (ajustes, recorte, datos), al guardar se pregunta si **sobrescribir el
  archivo anterior** o **guardar como nuevo**. Al sobrescribir se escribe aparte y se sustituye al final: si algo
  falla, el anterior queda intacto.
- **Escaneo incompleto**: lo escaneado se guarda siempre; si se **descarta** continuarlo (o se reanuda y se completa),
  la parte incompleta sale del lote y su archivo va a la **Papelera de reciclaje**.

## Funciones

| Área | Qué hace |
|---|---|
| **Escáner** | WIA 2.0 directo con el controlador de Epson. Resolución hasta 4800 ppp, 8 o 16 bits por canal (48 bits color), área por selección, tamaño de papel o detección automática. Incluye simulador para probar sin hardware. |
| **Perfiles** | Documento OCR, documento B/N (TIFF G4 / PDF muy ligero), documento a color, revista con destramado, fotografía, archivo 48 bits, restaurar foto antigua, varias fotos a la vez, ampliación 2400 ppp. |
| **Varias fotos** | Detecta cada fotografía sobre la cama, la endereza y la guarda por separado. |
| **Ajustes** | Niveles automáticos, restauración de colores desvanecidos, balance de blancos, brillo/contraste/gamma/saturación, eliminación de polvo, reducción de ruido, enfoque, destramado, blanqueado de fondo, enderezado de texto, rotación. Vista previa en vivo. |
| **Color consistente** | Fija una referencia de color: las correcciones automáticas se calculan una sola vez y se aplican idénticas a todos los escaneos (también entre sesiones). Brillo/contraste del escáner fijos y perfil sRGB incrustado en los archivos. |
| **Escaneo por partes** | Asistente para fotografías más grandes que la cama: 2, 3, 4, 6, 9 tomas o libre. Indica dónde colocar la foto, comprueba el solapamiento en cada toma, alinea con SIFT + RANSAC (modelo rígido) y refinamiento subpíxel ECC, iguala la exposición y funde sin costuras. También une archivos ya escaneados. |
| **Salida** | TIFF (LZW / G4 1 bit), PNG, JPEG y PDF con resolución incrustada. PDF de todo el lote, reordenable arrastrando. |
| **OCR** | **Combinado (recomendado):** cada página se lee con *todos* los modelos instalados (Tesseract con español + inglés, español, inglés y español antiguo; **PaddleOCR PP-OCRv5** —el mejor OCR libre actual, vía RapidOCR/ONNX— y el OCR integrado en Windows) y se elige, palabra por palabra, la lectura en la que más coinciden; las tildes y diéresis las deciden los modelos que conocen ese idioma, con ayuda del diccionario. **Idiomas:** español (siempre el predeterminado), inglés, francés, alemán y español antiguo; también combinaciones (español + francés, español + alemán…). También: **OCRmyPDF** o **Tesseract** directo. Opción de guardar también el texto en `.txt`. |
| **Interfaz** | Diseño inspirado en macOS con tema claro, oscuro o automático según Windows. |

## Modos del V39 II (medidos en este equipo)

| Modo | Resolución | Notas |
|---|---|---|
| **Epson directo** (por defecto, 8 bits) | todas: 300/600/1200/2400/4800 nativas; las demás se escanean a la nativa superior y se reescalan; 6400/9600 = 4800 ópticos interpolados por ScanStudio | Usa la biblioteca de Epson (`es2command.dll`, protocolo ESC/I) sin TWAIN: **sin límite de área**, cama completa en una sola pasada (40 800 × 56 160 px a 4800 ppp, comprobado). |
| **Alta resolución (TWAIN, Epson Scan 2)** | 50–4800 ppp | Sólo como respaldo automático si el modo directo falla. |

Cancelar un escaneo directo es ordenado: se pide al escáner que se detenga (orden de cancelación del firmware) y
se espera a que el carro vuelva; matar el proceso a mitad de escaneo dejaba el V39 II bloqueado hasta apagarlo.
| **Rápido (WIA)** | 50–1200 ppp | Ligeramente más rápido a 1200 ppp; ideal para documentos. |

### Modo «Epson directo» (una pasada, como VueScan)

- El controlador TWAIN no acepta más de ~31 200 px de ancho (6,5" a 4800 ppp) y obliga a escanear una carta en
  2 franjas. Ese tope no es del hardware: lo aplica la biblioteca de Epson con el valor que declara el firmware.
  El escáner escanea sin problema el ancho completo (40 800 px a 4800 ppp, comprobado con datos reales a ambos
  lados del límite).
- ScanStudio abre el escáner con `es2command.dll` en un proceso aparte y eleva ese tope **sólo en la memoria de
  ese proceso**: no modifica archivos, el controlador ni el firmware. Si no reconoce la estructura con seguridad
  no toca nada (y escanea en franjas).
- Color: gamma 1.8 del escáner (igual que Epson Scan 2) con tablas **lineales** (Epson Scan 2 recorta niveles
  por debajo de 38 y por encima de 228) y la matriz de color del sensor que usa Epson.
- Si falla antes de recibir datos (escáner ocupado, etc.) el escaneo se repite automáticamente por TWAIN.
- Desactivar: variable de entorno `SCANSTUDIO_NO_DIRECT=1`.

El controlador de Epson entrega a otros programas **24 bits color / 8 bits gris**; no ofrece 48 bits ni por TWAIN ni por WIA.

Velocidad a calidad máxima (área 50 × 50 mm): 4800 ppp ≈ 287 s · 2400 ppp ≈ 77 s · 1200 ppp ≈ 23–25 s.
El tiempo depende del **alto** del área (líneas del carro): coloque el lado largo del original a lo ancho de la cama.
La app muestra el tiempo estimado antes de escanear.

### Velocidad a 4800 ppp (medida)

| Modo | ms por línea | Foto 10 × 15 cm (a lo ancho, 102 mm de alto) | Cama completa (297 mm) |
|---|---|---|---|
| Color (Epson directo) | 27.7 | ≈ 9.3 min | ≈ 26 min, **1 pasada** |
| **Color rápido** (gris 4800 + color 1200, fundidos) | ≈ 11 | **≈ 4 min** | ≈ 11 min |
| **Escala de grises** | 9.2 | **≈ 3.1 min** | ≈ 8.6 min |

- El tiempo depende sólo del alto (líneas); el ancho no influye (2" y 8,5" de ancho: los mismos 27.7 ms/línea).
  Por eso una sola pasada de ancho completo tarda **la mitad** que las 2 franjas de TWAIN.
- La cama completa en color a 4800 ppp no puede bajar de ~26 min en este escáner: lo limita el motor/LED, no el
  USB ni el programa. Para ≤ 5 min a 4800 ppp: escanee sólo la zona del original, use «Color rápido» o gris.
- El sensor CIS hace 3 exposiciones (R, G, B) por línea en color y 1 en gris: por eso el gris es ~3× más rápido.
- «Color rápido» toma el detalle de la pasada en gris y el color de una pasada a 1200 ppp; en pruebas conserva
  la nitidez de 4800 ppp (PSNR 35.9 dB frente a 31.3 dB de ampliar el color).

### Límites del controlador Epson (descubiertos y resueltos en la app)

- Áreas con un lado < 1" (25.4 mm): el controlador las ignora y escanea la cama entera. La app amplía el área y recorta.
- **Ancho** > ~31 200 px (≈ 165 mm a 4800 ppp) por TWAIN: también se ignora. El **alto** no está limitado
  (52 913 px comprobados). Por TWAIN una carta a 4800 ppp se escanea en **2 franjas** que se unen solas; con el
  modo **Epson directo** (por defecto) se escanea en **1 pasada**.
  Antes de escanear, la app avisa del número de pasadas, el tiempo y la memoria.

### Escaneo en vivo y seguridad

- La imagen aparece **mientras se escanea** (modo TWAIN) y el avance se actualiza **de 1 en 1 %**.
- Las franjas se escriben **en disco a medida que llegan**: si el escaneo falla o se cancela, **se guarda lo que
  se alcanzó a escanear** (marcado «incompleto») aunque el guardado automático esté apagado.
- Imágenes enormes: se mantienen en disco (sin agotar la RAM) y el TIFF se escribe por bloques (BigTIFF).
- Si falta memoria para aplicar ajustes, se guarda el escaneo original; si un formato falla, se guardan los demás.
- Los errores quedan registrados en `%LOCALAPPDATA%\ScanStudio\registro.txt`.

### Guardar imágenes enormes (página completa a 4800 ppp ≈ 2 200 Mpx, 6,5 GB)

- Los ajustes se aplican **por franjas** leídas del disco; los parámetros automáticos de color se calculan una vez
  (como el bloqueo de color), así que no hay saltos de tono entre franjas.
- **PDF**: se escribe con un generador propio (la página va en franjas JPEG unidas sin rendijas); Pillow/img2pdf
  no admiten más de ~179 Mpx. **TIFF**: BigTIFF por mosaicos. **JPEG/PNG**: directo desde disco con resolución.
  **WebP** no admite más de 16 383 px por lado (se avisa). El **OCR** se omite en páginas así de grandes (avisa).
- Si un formato o los ajustes fallan, se guardan igualmente los demás formatos / el escaneo original: nunca se
  pierde un escaneo. Probado con un escaneo real de 38 678 × 56 160 px: PDF de 297 MB en 16 s.

### Recorte automático y ajuste a mano

- Detecta cada original aunque la tapa tenga sombra en degradado, y separa originales juntos por el hueco de tapa
  que hay entre ellos (aunque tenga sombra).
- El recuadro se puede **ajustar con el ratón** en la vista previa: esquinas (cuadrados), lados (círculos) o
  arrastrando el interior para moverlo. Lo ajustado se usa para escanear sólo esa zona y para recortar exactamente.
- **Importar (Ctrl+I)** escaneos ya hechos: archivos o carpetas enteras (con subcarpetas, sin «Originales»), en
  cualquier formato que lean OpenCV/Pillow/tifffile (TIFF y GIF de varias páginas, PNG/TIFF de 16 bits, BMP, WebP,
  JPEG 2000, PSD…) y **PDF** (cada página a la resolución del escaneo incrustado). Cada página se recorta (todas las
  fotos que tenga) y se gira/endereza automáticamente. Se procesan **lotes de 100 páginas**; lo demás queda en cola
  («Siguiente lote» / «Vaciar cola» en el panel Lote). Con guardado automático, cada lote se guarda, se libera de la
  lista y el siguiente empieza solo. Soltar archivos o carpetas sobre la ventana hace lo mismo; «Abrir» los abre sin
  recortar. HEIC/AVIF requieren instalar `pillow-heif`.
- **Registro de procesados**: una página queda registrada cuando todos sus recortes se guardan
  (`%LOCALAPPDATA%\ScanStudio\procesados.json` y `procesados.csv`). Al volver a cargar una carpeta se saltan
  (opción «Saltar documentos ya procesados»); se reconoce por nombre + tamaño + fecha, aunque la carpeta se mueva.
- **Procesar carpeta en bloque** (flecha de Importar): carpeta con subcarpetas; en cada subcarpeta los recortes se
  guardan en una carpeta por tipo (`PDF\`, `PNG\`, `JPG\`, `JXL\`…) con el nombre del original (`_1`, `_2` por
  foto; `_p01` por página de PDF) y cada original se mueve a `Originales\` cuando todas sus páginas están guardadas.
  Todo solo, por lotes de 100; repetirlo procesa únicamente lo nuevo. Nunca sobrescribe.
- **Unir todas las imágenes en un solo PDF** (flecha de Importar): al terminar la importación, todas las imágenes
  recortadas, en orden, en un único PDF (con OCR si está activo) con el nombre de la carpeta importada: en la
  carpeta de salida, o en `<carpeta principal>\PDF\` si es en bloque. Se comprime cada imagen al importarla
  (memoria acotada aunque sean cientos).
- **Escaneo por partes**: hasta 4800 ppp y sin límite de tamaño de la unión (se procesa en disco por bloques;
  sólo hace falta espacio libre). Muestra la toma mientras se escanea, una vista previa de la unión y el recuadro
  de recorte (editable) sobre el resultado, que se aplica al agregarlo al lote.
  **Cancelar escaneo** detiene la toma en curso; si se detiene a medias (cancelada o por un fallo) se ofrece
  **Reanudar ahora** (sólo escanea lo que falta), **Continuar más tarde** o repetirla. **Continuar más tarde**
  guarda las tomas y la distribución (no caducan hasta terminar o descartar); se retoma con «Continuar un escaneo
  guardado…» en el asistente o con Reanudar (F9).
- **Escáner colgado**: si el escáner deja de enviar datos (3 min sin la primera línea, 2 min a mitad), se
  detiene y pide apagarlo y encenderlo, en lugar de esperar hasta 26 min y reintentar.
- **Guardado en segundo plano**: los guardados (y PDF) van a una cola propia; se puede seguir escaneando. Indicador
  «💾» y botón «✕» en la barra de estado; el «Cancelar» del escaneo no los interrumpe.
- **Temporales**: los de una página **ya guardada** se borran del disco en cuanto deja de estar en uso (al quitarla
  del lote, al cerrar ScanStudio o, si seguían abiertos, al abrirlo la próxima vez); las tomas de «Por partes» se
  borran al guardar la unión. Los de páginas sin guardar caducan a las 24 h de **ordenador encendido**
  (`QueryUnbiasedInterruptTime`; registro en `%LOCALAPPDATA%\ScanStudio\temporales.json`). Nunca se borra nada
  fuera de las carpetas temporales de ScanStudio.
- **Polvo y rayas**: el V39 II no tiene lámpara infrarroja/UV (el driver rechaza `digitalICE`). «Quitar polvo y
  rayas con doble pasada» sustituye SÓLO los píxeles que difieren entre las dos pasadas (180°); el resto queda
  intacto. Los filtros por software siguen disponibles, marcados como tales y apagados en los perfiles.
- **Avisos**: todos llevan «No volver a mostrar» (las preguntas recuerdan la respuesta). Se restablecen en
  Configuración.
- **Configuración** (barra): guardar configuraciones con nombre, aplicarlas y elegir la predeterminada al abrir.
- **JPEG XL (.jxl)** como formato de salida (8/16 bits; calidad 100 = sin pérdida), vía `imagecodecs`.
- **Editar recorte (Ctrl+E)** después de escanear: muestra el escaneo original con el recuadro de la página para
  reajustarlo; «Aplicar recorte» vuelve a recortar desde el original (sin perder calidad, se puede deshacer).
  **Enderezar (fino)** en Ajustes gira ±15° en décimas de grado.
- Giro automático para verlo derecho: por caras (detector YuNet de OpenCV, comparando la confianza en las 4
  orientaciones y a 3 escalas) o por texto; si la página sola no da pistas, se usa el giro de la vista previa.
- Imágenes de más de ~2 GB (p. ej. dos fotos a 4800 ppp): recorte, giro y «Color rápido» se hacen por bloques;
  OpenCV corrompe las filas pasados ~2 GB (franjas moradas).

### Reanudar un escaneo detenido (F9)

- Si un escaneo se cancela o falla a mitad, se guarda lo escaneado y la app ofrece **«Reanudar ahora»**
  (o más tarde con el botón **Reanudar** / F9).
- Sólo se escanea **lo que faltaba**, empezando **exactamente en la línea siguiente** a la última recibida: no se
  repite ninguna línea (ahorra tiempo). La unión usa la posición real en píxeles que informa el escáner para cada
  pasada, así que encaja sin solape ni hueco.
  Probado a 4800 ppp, ancho completo: cortado en la línea 1906 (posición 17 952 en la cama); la continuación empezó
  en la 19 858 = 17 952 + 1906 y la unión no se nota al 100 %.
- Si la continuación también se detiene, se puede volver a reanudar.
- **No mueva el original ni abra la tapa** entre la interrupción y la reanudación. Un escaneo nuevo descarta el
  pendiente. (No aplica a «Color rápido» ni al escaneo por zonas, que hacen varias pasadas.)

### Escaneo en serie (PDF de varias páginas)

Botón **«En serie» (F8)**: escanee página tras página («Escanear página N»), ordénelas arrastrando las miniaturas
o con ◀ ▶ / «Invertir», y pulse «Terminar y crear PDF» (con OCR si está activado).

**Libros:** por defecto se escanean en serie (opción «Libros: escanear en serie»). Cada página doble se añade al
mismo libro hasta pulsar **«Terminar libro y crear PDF»**. La serie se guarda sola en disco: con «Pausar», al
cerrar ScanStudio o tras un corte, queda pendiente y al volver a abrir (o al escanear el libro, o con F8) se ofrece
**continuarla**, dejarla para más tarde o descartarla.
Si sobre la cama hay **una sola hoja** (la portada, la contraportada o una hoja suelta) no se divide: se reconoce
porque no hay lomo (ni sombra del pliegue ni cambio de hoja) y el contenido —título, marco, renglones— pasa por
el centro sin margen interior. Sale recortada a su borde y derecha (también tapas de color). Si en algún caso eran
dos páginas, «Dividir páginas» las separa.

### Texto reconocido (OCR): revisar y corregir

Las páginas con texto reconocido muestran una **«T»** en su miniatura (naranja si hay palabras dudosas) y, junto al
número de páginas del lote, el botón **«Texto (OCR): n/N»**. Un clic abre la página y su texto, editable:

- **Fondo naranja**: palabras en las que los modelos no coincidieron. El texto lleva la lectura más probable y
  las demás quedan como **sugerencias** (con el modelo que las propuso): se ven al pasar el ratón, en la barra de
  sugerencias al poner el cursor en la palabra y con el **clic derecho**, como en el corrector de Word.
- **Subrayado rojo**: palabras que no están en el diccionario (sacado de los modelos de Tesseract instalados, más
  las que usted agregue). El clic derecho propone correcciones y «Agregar al diccionario».
- **Corregir automáticamente** aplica sólo lo claro (otra lectura del OCR que sí es palabra, una tilde o una
  confusión típica del OCR: rn→m, cl→d, 1→l…). Se deshace con Ctrl+Z.
- **Guardar cambios** actualiza el texto de esa página en el PDF ya guardado (y en su `.txt` / `.md`).
- Las palabras partidas con guion a final de línea se copian **completas** («Man-» + «cha» → «Mancha»), también en
  el PDF, el `.txt` y el `.md`, aunque continúen en el párrafo o la página siguiente.

**Unión final en Markdown:** al guardar el PDF final de varias páginas (serie, libro, «Exportar PDF», unir al
importar o convertir a un solo PDF) se guarda también un `.md` con todo el texto, marcando dónde **inicia** y
**termina** cada página (`<!-- INICIO DE PÁGINA n -->` … `<!-- FIN DE PÁGINA n -->`).

### Recorte inteligente

Con «Girar y enderezar automáticamente», tras escanear o recortar la app gira 90/180/270° y corrige la
inclinación según el texto (detector de orientación de Tesseract). En fotos sin texto la orientación no se puede
deducir con fiabilidad y se deja como está (el recorte por contorno ya las deja derechas).
- **Escanear sólo una zona**: en la vista previa ajuste el recuadro detectado o arrastre para marcar una zona
  (también con «Cama completa» o «Tamaño de papel»): sólo se escanea lo que queda dentro, y tarda menos.
- Detección automática de bordes / tamaño de papel predefinido: se desactivan antes de cada escaneo.
- Transferencia: por memoria en franjas (la «nativa» falla con imágenes de 4800 ppp).

### Datos del libro e imágenes dentro de las páginas
Al empezar un libro («En serie») se piden **título, autor, editorial y fecha**: van en los metadatos del PDF y de
cada página, el PDF se llama «Título - Autor» y se añaden las **dimensiones medias** de las páginas escaneadas.

El primer escaneo es la **portada** («Escanear portada»): se escanea a **1200 ppp** y se guarda como imagen de
archivo (master PDF + JPEG XL y PNG de producción, en la Galería, «Libros / Título - Autor», con los datos del
libro); al PDF del libro va una copia a la resolución de las páginas (como mucho 600 ppp). Se puede desmarcar en
«Datos del libro». Con un libro en curso cada escaneo se recorta como libro aunque el área sea «Cama completa» o
«Selección manual».

Tras cada escaneo de un libro se buscan **fotografías, grabados e ilustraciones** en las páginas (modelo de
maquetación PP-DocLayoutV3 de PaddleOCR, también lee el pie «Fig. 3. …»). Si hay alguna, se ofrece extraerlas:
se elige la calidad (300–2400 ppp) y se vuelve a escanear **sólo la zona donde están, en una única pasada** para
todas. Cada imagen se guarda como master (PDF + JPEG XL) y producción (PNG) en
`Galería\Libros\<Título - Autor>`, con los datos del libro del que sale. «Extraer imágenes» (Ctrl+Shift+E) lo
hace con la página seleccionada (recortando de ella).

## Biblioteca y Galería (Ctrl+B / Ctrl+G)
Una ventana al estilo de Fotos de iOS:
- **Fotos, Favoritas, Recientes**: cuadrícula de miniaturas cuadradas (tamaño ajustable); doble clic abre la
  imagen a pantalla completa (← → para pasar, «ⓘ» para sus datos, ♥ favorita). Abajo: **Calidades** (todos sus
  archivos), **Ver master file** y **Demás versiones**.
- **Personas**: los rostros se detectan (YuNet) y se reconocen (SFace) en el equipo; los parecidos se agrupan, se
  les pone nombre y las fotos nuevas se sugieren solas. Cada persona tiene su galería y sus categorías
  (políticos, diplomáticos, presidentes, comerciantes…).
- **Lugares** («País, Provincia, Ciudad», con coordenadas exactas y mapa), **Vistas**, **Fechas** (por año),
  **Medios** (fotografía, documento, pintura, grabado, litografía, mapa, postal…) y **Categorías**, como álbumes.
- **Libros**: portada, datos, PDF, transcripción (.md), «Ver imágenes» extraídas y editar datos (los cambios se
  escriben en el PDF, la transcripción y todas las imágenes sacadas del libro).
- **Carpetas**: cada carpeta de la galería es una carpeta real del disco. **Importar** imágenes sueltas o carpetas
  enteras (se conservan las subcarpetas; se copian, los originales no se tocan).
- Cada imagen tiene un **código único** (IMG-000123; libros LIB-0001). El buscador encuentra por código, título,
  personas, lugar, grabador, estudio, editorial, procedencia, libro, categoría…
- **Versiones**: copias iguales o la misma foto en otra calidad se detectan (huella perceptiva + puntos
  característicos), se enlazan solas si son idénticas y, si sólo se parecen, se proponen en «Posibles repetidas».
  La principal es la de mejor calidad.
- **Propiedad y custodia** (imágenes y libros): estado (en custodia, en préstamo, en restauración, perdido,
  robado…), propietario actual, ubicación actual del original, contacto y URL de origen si se descargó. La
  **línea de custodia** anota cada movimiento (ingreso, préstamo, devolución, traslado, venta, donación, pérdida,
  hallazgo…) con fecha, de quién a quién, dónde y notas, y deja al día el estado y la ubicación. «Estado y
  custodia» agrupa las imágenes por estado.
- **Exportar todo en 7z** (o sólo lo seleccionado): las imágenes en sus carpetas, los libros (PDF y
  transcripción), `catalogo.csv` (Excel), `catalogo.json` (todos los datos, versiones, personas y custodia) y una
  copia de la base de datos.
- Los datos (autor, fecha, personas, grabador, estudio, editorial, «imagen sacada de», URL, medio, lugar, estado,
  propietario, custodia…) se guardan también dentro de los archivos (XMP).

## Originales antiguos

| Función | Dónde | Qué hace |
|---|---|---|
| **Doble pasada 180°** | Escaneo → Original | Escanea, pide girar la foto, vuelve a escanear y combina alineando con precisión subpíxel. Cancela la textura del papel (seda, perla), los reflejos y el polvo. |
| **Eliminar rayas** | Ajustes → Limpieza | Detecta trazos finos y largos (rayas, grietas de emulsión) y los rellena con su entorno. 8 y 16 bits. |
| **Modo libro** | Área «Libro abierto» o perfil «Libro antiguo» | Conserva los colores (sin filtros por defecto). Busca el contorno del libro sobre la cama (también inclinado) y **el borde de cada página por separado** (las hojas no siempre coinciden con la tapa), y separa las dos páginas por el lomo. «Quitar sombra del lomo» y «Enderezar renglones curvados» quedan como opciones en Ajustes. El lomo se busca en vertical **u horizontal** (libro colocado de lado) combinando la sombra del pliegue, el cambio de color entre páginas (p. ej. guarda de color junto a página blanca) y el hueco sin texto; admite lomo ligeramente inclinado. Si el lomo apenas se ve, divide por el centro y lo avisa. |
| **Dividir páginas (Ctrl+D)** | Barra → «Dividir páginas» | Muestra la línea de corte sobre el escaneo original (o el archivo importado, también PDF): arrastre los extremos para inclinarla o el centro para moverla, «Girar línea» (vertical ↔ horizontal), «Detectar lomo» de nuevo. Vuelve a recortar desde el original, sin perder calidad; se puede deshacer. |
| **OCR español antiguo** | Salida → OCR → Idioma | Modelo oficial `spa_old` de Tesseract (ſ larga, ç, ortografía histórica), combinado con español moderno. |
| **Datos de archivo** | Ajustes → Datos de archivo | Título, fecha, lugar, personas, álbum, autor, derechos y notas. Se incrustan como XMP/EXIF (JPEG, WebP, TIFF y PNG de 8 bits), en las propiedades del PDF y en archivo `.xmp` para TIFF/PNG de 16 bits y JPEG 2000. El Explorador de Windows muestra título, etiquetas y comentarios. Sin página seleccionada, los datos son la plantilla de los próximos escaneos. |

## Comodidad y robustez

- **Deshacer / rehacer** (Ctrl+Z / Ctrl+Y): ajustes, giros, eliminar, separar páginas y datos de archivo.
- **Antes / después**: botón en la barra o mantener pulsada la **barra espaciadora**.
- **Arrastrar y soltar** imágenes o carpetas sobre la ventana.
- **Cancelar** escaneos TWAIN, OCR y guardados largos (el proceso auxiliar se detiene de inmediato).
- OCR con tiempo límite, progreso por página, `--deskew` (si no se enderezó antes) y `--skip-text`.
- Menor uso de memoria: sin conversión a `float32` cuando no hay ajustes de tono, y el PDF de lote comprime
  cada página en cuanto se procesa.
- Destramado que conserva bordes y texto; reducción de ruido rápida en imágenes grandes.

## Color de 48 bits (carpeta vigilada)

El controlador de Epson **no entrega 48 bits a otros programas** (ni por TWAIN ni por WIA; la opción no aparece
cuando otra app abre su ventana). Para archivo en 48 bits:

1. En ScanStudio: Salida → «Importación automática (48 bits)» → active la casilla (carpeta por defecto:
   `Imágenes\ScanStudio\Entrada 48 bits`).
2. Escanee con **Epson Scan 2** (Modo Fotografía → Tipo de imagen «Color de 48 bits», formato TIFF) o con
   **VueScan**, guardando en esa carpeta.
3. Cada archivo nuevo aparece en el lote con sus 16 bits por canal y su resolución. Ajustes, unión por partes y
   exportación a TIFF / PNG / JPEG 2000 conservan los 16 bits (JPEG, WebP y PDF son de 8 bits por definición).

La app espera a que el archivo termine de escribirse antes de importarlo y no vuelve a importar los que ya estaban.

## Formatos de salida

Marque varios a la vez (Salida → Formatos): TIFF, PNG, JPEG, WebP, JPEG 2000 y PDF (con OCR opcional).
Cada página se guarda en todos con el mismo nombre base. «Exportar lote a PDF» une todas las páginas en un PDF.

## Convertir archivos (Ctrl+Shift+C)

Botón **«Convertir»**: convierte por lotes imágenes y PDF ya existentes (arrastre archivos o carpetas a la lista).

- Formatos: JPEG, PNG, TIFF, WebP, JPEG 2000, JPEG XL, PDF (uno por archivo o **todo en un PDF**), **TIFF
  multipágina** y **texto (OCR)**.
- Calidad, rango de páginas de PDF/TIFF («1-3, 5»), tamaño (igual, a N ppp, lado máximo o %), color / grises /
  blanco y negro, 16 → 8 bits y PDF con OCR.
- Nunca sobrescribe: si el nombre existe añade un número. Destino por defecto
  `Documentos\ScanStudio\Convertidos` (se recuerda).

## Ajustes del sistema recomendados

- Desactivar la **suspensión selectiva USB** del plan de energía (evita pausas y errores de «ocupado»).
- Quitar **Epson Event Manager** del inicio de Windows si no usa los botones del escáner: retiene el dispositivo.
- No tener abiertos a la vez VueScan, Epson ScanSmart o Epson Scan 2.
- Conectar el escáner directo al equipo (no a un hub).

## Consejos para el V39 II

- El sensor CIS tiene poca profundidad de campo: el original debe quedar plano sobre el cristal.
- La tapa se desmonta: para fotos grandes, quítela y presione con un libro o una cartulina blanca.
- Más de 1200 ppp rara vez aporta detalle en fotos en papel; úselo sólo para originales pequeños.
- Si aparece «escáner ocupado», cierre VueScan, Epson Scan 2 o Epson Event Manager.

## Pruebas

```powershell
python -m tests.test_core
```

```powershell
python -m tests.test_gui
```

```powershell
python -m tests.test_direct
```

```powershell
python -m tests.test_resume
```

Cada archivo `tests\test_*.py` se ejecuta igual (`python -m tests.<nombre>`). Las pruebas usan una configuración
y carpetas temporales propias: no tocan la configuración ni los archivos del usuario.

## Descargar o compilar

- **Listo para usar**: descargue `ScanStudio_V39_Windows.zip` de la página *Releases*, descomprímalo y abra
  `ScanStudio V39.exe` (no necesita Python).
- **Desde el código**: Python 3.12, `pip install -r requirements.txt` (más `imagecodecs`, `pypdfium2` y
  `pyinstaller` para compilar) y `python build.py` → `dist\ScanStudio V39\`.

Requisitos: Windows 10/11 y el controlador **Epson Scan 2** del V39 II (para el modo «Epson directo» se usa la
biblioteca `es2command.dll` que instala Epson; **no** se incluye en este repositorio). OCR opcional: Tesseract OCR
(con los modelos `spa`, `eng`, `fra`, `deu`, `spa_old` de *tessdata_best*) y `pip install ocrmypdf`. El paquete de
Windows ya trae PaddleOCR PP-OCRv5 (RapidOCR + ONNX Runtime, Apache-2.0); desde el código:
`pip install --no-deps rapidocr onnxruntime` más `omegaconf pyclipper shapely colorlog tqdm requests pyyaml six`
(sin `opencv-python-headless`, que chocaría con `opencv-python`).

## Licencia

ScanStudio V39 es software libre bajo la **GNU General Public License v3.0** (ver [LICENSE](LICENSE)).
Incluye los modelos de caras YuNet (MIT) y SFace (Apache-2.0) de OpenCV Zoo, el de maquetación PP-DocLayoutV3 de PaddleOCR con RapidLayout (Apache-2.0), py7zr (LGPL-2.1) y los modelos PP-OCRv5 de PaddleOCR con RapidOCR y ONNX Runtime (Apache-2.0 / MIT). Epson y Perfection son marcas de
Seiko Epson Corporation; este proyecto no está afiliado a Epson.
