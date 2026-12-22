# Plan: app de escritorio offline para PDF

Estado (2026-12-22): fases 0 a 5 hechas. Resultados en las secciones 8 a 13.

## 1. Principios

1. **Offline de verdad.** La app no abre conexiones: sin telemetría, sin actualizador, sin descargas en tiempo de ejecución. Los modelos de OCR van incluidos o se instalan desde un fichero local.
2. **Nunca se pisa el original sin querer.** Se guarda en un temporal y se renombra al final; "Guardar como" es lo predeterminado la primera vez.
3. **Todo se puede deshacer** hasta guardar.
4. **Decir los límites.** Si una operación pierde fidelidad (PDF→DOCX, edición de texto) o invalida una firma, la app avisa antes.

## 2. Stack

| Pieza | Elección | Licencia | Uso |
|---|---|---|---|
| Lenguaje | Python ≥ 3.12, gestionado con `uv` | | |
| Interfaz | PySide6 (Qt 6) | LGPL/GPL | ventana, miniaturas, visor |
| Motor PDF | PyMuPDF | **AGPL** o comercial | render, texto, anotaciones, formularios, censura |
| Estructura PDF | pikepdf (qpdf) | MPL-2.0 | reparar, cifrar, linearizar, metadatos |
| PDF → DOCX | pdf2docx | MIT | conversión editable |
| DOCX/ODT/PPTX/XLSX → PDF | LibreOffice en modo `--headless` | proceso externo | conversión |
| OCR | Tesseract (spa, glg, eng), proceso externo | Apache-2.0 | escaneados con texto buscable |
| PDF/A | Ghostscript, proceso externo | AGPL | archivo a largo plazo |
| Firma digital | pyHanko | MIT | certificados .p12, validación |

**Por qué no Electron/Tauri:** los motores buenos para esto son de Python o C. Con una interfaz web habría que mantener igualmente un proceso Python detrás, más el puente entre ambos.

**Puntos a vigilar**
- PyMuPDF es AGPL: sin problema para uso personal o publicando el código. Para distribuir la app cerrada haría falta licencia comercial, o cambiar a pypdfium2 + pikepdf, con bastante más trabajo de edición. Por eso el motor queda aislado (sección 3).
- pdf2docx ya no tiene mantenimiento activo de Artifex. Va detrás de una interfaz para poder sustituirlo.
- LibreOffice es una dependencia grande: se usa el instalado en el sistema y, si falta, solo se desactiva esa conversión.

**Este equipo:** Mint 21.3 trae Python 3.10, y las versiones actuales de PyMuPDF, pikepdf, pyHanko y OCRmyPDF piden ≥ 3.11: hay que instalar otro Python con `uv`, sin tocar el del sistema. LibreOffice 7.3 ya está; faltan `uv` y Tesseract.

## 3. Arquitectura

```
src/euamopdf/
  core/          sin Qt
    document.py    lista de páginas, deshacer/rehacer, rangos
    marks.py       numeración, encabezado y pie, marca de agua
    edits.py       anotaciones, campos y contraseñas; coordenadas
    engine.py      PyMuPDF: abrir, dibujar, rellenar, anotar, componer, guardar
    content.py     texto e imágenes que ya tiene el PDF, censura
    convert.py     imágenes, Office, Word, compresión
    ocr.py         reconocer texto con Tesseract
    sign.py        firmar y comprobar firmas
    compare.py     informe de diferencias entre dos PDF
    batch.py       lotes y recetas
    progress.py    avance de la tarea en curso
  session.py     copias privadas de los PDF abiertos
  workers.py     procesos aparte para el motor
  ui/            ventana, miniaturas, visor, cola de render
tests/
```

Decisiones clave:

- **Modelo de páginas virtual.** El documento abierto es una lista de `(origen, nº de página, rotación, recorte)`. Reordenar, borrar o mezclar varios PDF solo cambia la lista; el PDF se construye al guardar. Así es instantáneo y deshacer sale casi gratis.
- **Ediciones de contenido** (texto, imágenes, censura): sobre una copia de trabajo, con instantánea de la página afectada para deshacer.
- **Procesos, no hilos**, para lo pesado: PyMuPDF no admite uso multihilo, y un PDF corrupto que tumbe el motor no debe cerrar la app.
- **Render perezoso** de miniaturas y páginas visibles, con caché limitada.

## 4. Funciones

**Organizar:** reordenar arrastrando, combinar varios PDF, extraer, dividir (rangos, cada N páginas, marcadores, tamaño), rotar, borrar, duplicar, insertar páginas en blanco, recortar, varias páginas por hoja.

**Convertir:** PDF ↔ imágenes (PNG/JPG, DPI a elegir), PDF → DOCX, Office → PDF, PDF → texto/Markdown, extraer imágenes incrustadas, tablas → CSV/XLSX.

**Formularios:** rellenar campos AcroForm, aplanar, importar/exportar datos, escribir encima cuando no hay campos reales, crear campos.

**Sellos:** número de página (posición, formato, inicio, saltar portada, romanos), encabezado/pie, marca de agua.

**Anotar:** resaltar, subrayar, notas, dibujo, formas, firma como imagen.

**Editar:** añadir texto e imágenes, mover/sustituir/borrar imágenes, modificar texto existente, enlaces, marcadores.

**Seguridad:** contraseña y permisos, censura real (elimina el contenido, no lo tapa), limpiar metadatos, firma digital con certificado.

**Extra:** OCR, comprimir, comparar dos PDF, reparar, PDF/A, buscar, imprimir, procesado por lotes con recetas guardadas.

**Fuera de alcance:** formularios XFA dinámicos, nube, colaboración, saltarse contraseñas desconocidas.

### Lo difícil

- **Editar texto existente.** Un PDF guarda glifos colocados, no párrafos, y a menudo la fuente incrustada solo contiene las letras usadas. Se hará por línea o bloque: borrar el original y reescribir con la misma fuente si sirve, o una parecida avisando. No habrá reflujo entre páginas como en Word.
- **PDF → DOCX.** Bien con texto corrido y tablas simples; regular con maquetación compleja. Dos modos: "editable" e "idéntico" (cada página como imagen). Los escaneados pasan antes por OCR.

## 5. Fases

Cada fase deja una app utilizable.

| Fase | Contenido | Se da por terminada cuando |
|---|---|---|
| **0. Pruebas técnicas** | Entorno; render en Qt; edición de una línea de texto; PDF→DOCX con PDF propios; empaquetado mínimo | Sabemos si el motor sirve y qué calidad dan edición y DOCX |
| **1. Organizar (MVP)** | Visor, miniaturas, combinar, dividir, reordenar, rotar, deshacer, guardado seguro | Se mezclan 3 PDF y se guarda; un PDF de 500 páginas va fluido |
| **2. Sellos y conversión** | Numeración, marca de agua, imágenes ↔ PDF, Office → PDF, PDF → DOCX, comprimir | Cada conversión funciona, con progreso y cancelación |
| **3. Formularios y anotaciones** | Rellenar, aplanar, resaltar, notas, firma como imagen, contraseñas | Lo rellenado se ve igual en otros lectores (Okular, Firefox, Acrobat) |
| **4. Edición** | Texto e imágenes, censura, enlaces, marcadores | Lo censurado no aparece al extraer el texto ni en el fichero |
| **5. Avanzado** | OCR, firma digital, comparar, lotes, crear campos, PDF/A | Por función |
| **6. Distribución** | Instalador, icono, asociar `.pdf`, manual | Se instala en un equipo limpio y sin red |

## 6. Pruebas

- `core/` con pytest y un conjunto de PDF: cifrado, escaneado, con formulario, firmado, rotado, tamaños mezclados, corrupto, 500+ páginas.
- Tras cada operación: reabrir, validar con qpdf y comparar el render de las páginas que no debían cambiar.
- **Prueba de offline:** ejecutar la batería sin red (`unshare -rn`) y fallar si algo intenta conectarse.
- Los PDF son entrada no fiable: no ejecutar su JavaScript ni abrir enlaces sin confirmación.

## 7. Decisiones

Tomadas (2026-12-22):

- **Nombre:** `euamopdf`, como el repositorio.
- **Linux primero.**
- **Uso personal y código abierto**, con publicación posterior en GitHub. Licencia del proyecto: AGPL-3.0-or-later, compatible con PyMuPDF.

Pendientes:

| Decisión | Supuesto mientras tanto |
|---|---|
| Idioma de la interfaz | Español, con textos preparados para traducir |

## 8. Resultados de la fase 0

Pruebas en `spikes/`, con PDF generados por LibreOffice (no con PDF reales).

| Prueba | Resultado |
|---|---|
| Rendimiento, 501 páginas | Miniatura 1,7 ms/pág; página a 144 dpi 15 ms; reordenar todo y guardar 0,2 s |
| Editar una línea | Funciona. El texto viejo desaparece del texto extraíble y el resto de la página no cambia |
| PDF → DOCX | Texto, tabla, imagen y columnas bien. **Mal:** las listas salen como tabla sin bordes y cortada, los títulos pierden su estilo, 3 páginas pasan a 4 |
| Empaquetado (PyInstaller) | 351 MB; arranca y funciona sin red |

Consecuencias para el diseño:

- **Fuentes incrustadas:** pueden venir sin tabla Unicode, y PyMuPDF cree entonces que no contienen ninguna letra. Se reconstruye la tabla a partir del texto del documento (`spikes/s2b_font.py`). Si falta alguna letra, se usa la misma familia del sistema vía fontconfig, o una parecida avisando.
- **DOCX:** en la fase 2, postprocesar la salida de pdf2docx para recuperar listas y títulos.
- **`libxcb-cursor0`:** Qt la necesita en X11 y Mint 21.3 no la trae. En desarrollo se instala con apt; el paquete final la incluye.

## 9. Resultados de la fase 1

- `Document.select` de PyMuPDF descarta el formulario, las capas y los adjuntos del PDF. `engine._select` los conserva; usar siempre esa función.
- Comprobado con 4 PDF reales (57 páginas mezcladas, invertidas y giradas): resultado válido para qpdf y mismo aspecto que los originales.
- Pendiente: dividir por tamaño, recortar, cancelar tareas largas, etiquetas de página (i, ii, 1…) tras reordenar. Falta probar con un escaneado y un formulario con campos reales.

## 10. Resultados de la fase 2

- **Marcas:** son propiedades del documento y se recalculan al reordenar. La vista previa y el PDF guardado se comparan píxel a píxel en las pruebas, con giros y recortes.
- **Office → PDF:** LibreOffice se ejecuta sin red (`unshare`) y con los enlaces externos bloqueados. Sin eso, un documento con una imagen enlazada sí hace peticiones.
- **PDF → DOCX:** recupera listas y títulos, incluye anotaciones y campos, y avisa si falta texto. Siguen fallando las tablas complejas (anchos de columna) y las figuras hechas con recuadros.
- **Compresión:** propia (`convert._shrink_images`). `Document.rewrite_images` de PyMuPDF aumentaba el tamaño de un PDF real de 3,4 a 4,6 MB.
- **Pendiente:** marca de agua con imagen, texto/Markdown, tablas → CSV, extraer imágenes incrustadas.

## 11. Resultados de la fase 3

- **Anotaciones y campos** viajan con la página y se deshacen como todo lo demás. La vista previa usa el mismo código que el guardado; las pruebas comparan ambos con todos los giros.
- **Comprobado con Poppler** (el motor de Okular y Evince): se ve igual que en la app. Falta mirarlo en Firefox y Acrobat.
- Textos y firmas se escriben como contenido de la página; el resto, como anotaciones estándar que otros programas pueden editar.
- **Contraseñas:** AES-256. Un PDF abierto con contraseña la conserva al guardarlo.
- **Límites:** no se ejecuta el JavaScript de los formularios (sumas automáticas, formatos) ni se admite XFA dinámico. Las anotaciones que ya traía el PDF se ven, pero no se pueden cambiar ni borrar.
- **Pendiente:** formas, importar/exportar datos de formularios, crear campos (fase 5).

## 12. Resultados de la fase 4

- **PyMuPDF fijado a 1.28 (`<2`).** De la 2.0 a la 2.3, al borrar una palabra el resto de su línea se desplaza (8 puntos en la prueba). Antes de subir de versión, pasar `tests/test_content.py`.
- **Cambiar texto:** por líneas. Lo anterior al cambio no se toca y lo que se conserva detrás mantiene su fuente y su separación. Se reutiliza la fuente incrustada si tiene las letras; si no, se usa una parecida y se avisa.
- **Censura:** elimina texto, píxeles, trazos, campos, notas y enlaces de la zona, y también el texto oculto para accesibilidad (`/ActualText`), que PyMuPDF deja en el fichero. Después se vuelve a leer la página y, si queda algo, no se guarda. Las pruebas buscan el dato en el fichero descomprimido, también al dividir, comprimir, aplanar y pasar a Word.
- **La censura no toca** los marcadores, los adjuntos, los metadatos ni otras apariciones del mismo dato: la app lo recuerda al guardar.
- **Dibujos:** uno con curvas o muchos trazos se elimina entero aunque la censura solo lo toque, junto con los que haya dentro de su recuadro (se ve en la vista previa). Los fondos, marcos y líneas sencillas tapados en parte se conservan bajo el negro.
- **Límites:** el texto no se reparte entre líneas (uno más largo se sale por la derecha), y no se cambian textos inclinados ni los que forman parte de una imagen.
- **Pendiente:** buscar y censurar todas las apariciones.

## 13. Resultados de la fase 5

- **OCR:** se llama a Tesseract directamente, sin OCRmyPDF. El texto es una capa invisible que se añade como una edición más: se deshace y no cambia el aspecto. Las palabras se recolocan con las cajas del hOCR, porque la capa que genera Tesseract las hace más cortas: al censurar una quedaba a la vista su última letra.
- **OCR, límites:** una página boca abajo con poco texto puede salir mal si no se gira antes. Al pasar a Word una página reconocida va el texto, sin la imagen.
- **Firma:** pyHanko, formato PAdES, visible o invisible. Una segunda firma conserva la primera. Comprobado también con Poppler (`pdfsig`). Sin conexión no hay sello de tiempo ni consulta de revocación; la confianza se mira en las autoridades del sistema. Falta probar con un certificado real (FNMT, DNIe exportado).
- **Comparar:** empareja páginas, marca palabras quitadas y añadidas, y, si el texto es igual, lo que se ve distinto. En el peor caso probado (300 páginas, todas distintas) tarda 25 s.
- **PDF/A-2b:** con Ghostscript. Los 7 ficheros probados pasan veraPDF 1.30. Fija campos y anotaciones, no admite contraseña y puede ocupar bastante más (uno pasó de 3,6 a 10,3 MB).
- **Crear campos:** texto, varias líneas, casilla y lista. Se pueden rellenar en la app tras guardar y volver a abrir. Faltan los grupos de opciones.
- **Lotes:** recetas en JSON en la carpeta de configuración; también desde la terminal (`--lote`). Un fichero que falla no detiene a los demás y nunca se pisa nada.
- **Pendiente, sin fase asignada:** buscar texto, imprimir, recortar, varias páginas por hoja, tablas a CSV, extraer imágenes en bloque.
