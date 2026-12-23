# Manual de euamopdf

Todo se hace en tu equipo: la aplicación no se conecta a internet. Mientras no guardes, el fichero original no cambia, y todo se puede deshacer con **Ctrl+Z**.

## Abrir y guardar

- **Abrir** (Ctrl+O) o arrastrar ficheros a la ventana. Además de PDF, abre imágenes y, con LibreOffice instalado, documentos de oficina.
- Si abres varios a la vez, se juntan en un documento nuevo. **Añadir** (Ctrl+Mayús+O) mete más ficheros detrás de la página seleccionada.
- **Guardar** (Ctrl+S) pregunta la primera vez si quieres sustituir el original o guardar una copia.

## Páginas

- Arrastra las miniaturas para cambiar el orden. Con Ctrl o Mayús seleccionas varias.
- Girar, duplicar, eliminar o insertar una en blanco: menú **Páginas** o botón derecho.
- **Extraer selección** (Ctrl+E) guarda esas páginas en otro PDF. **Dividir** separa por rangos, cada cierto número de páginas o por marcadores.
- **Numerar** (Ctrl+Mayús+N) pone números, encabezado y pie. La marca de agua está en el menú **Marcas**.

## Buscar e imprimir

- **Buscar** (Ctrl+F) no distingue mayúsculas ni tildes. Intro o F3 van a la siguiente aparición y Mayús+F3 a la anterior. No encuentra palabras cortadas con guion al final de una línea.
- **Imprimir** (Ctrl+P) ajusta cada página al papel.

## Anotar y rellenar

- Resaltar (Ctrl+H), subrayar (Ctrl+U) y tachar: arrastra sobre el texto.
- **Escribir** (Ctrl+T) añade texto donde hagas clic. **Nota**, **Dibujar** y **Firma** (una imagen de tu firma) funcionan igual.
- Los campos de los formularios aparecen en azul: haz clic para rellenarlos y usa Tab para ir al siguiente.
- **Campo** crea campos nuevos: arrastra para dibujarlos. Se rellenan después de guardar y volver a abrir.
- Con **Seleccionar** puedes mover lo añadido, cambiarlo con doble clic o borrarlo con Supr.

## Modificar lo que ya hay

- **Modificar** (Ctrl+M): haz clic en una línea para reescribirla, o en una imagen para moverla, estirarla o borrarla. El texto no pasa a la línea siguiente si se alarga.
- **Enlace** (Ctrl+K): enlaza a una web o a otra página. Con Ctrl+clic se sigue.
- **Marcadores** (F9): añadir, renombrar con doble clic y ordenar arrastrando.

## Censurar

**Censurar** elimina de verdad lo que tapa cuando guardas. En la barra de búsqueda, **Censurar todas** marca todas las apariciones de un texto.

Antes de compartir el fichero, revisa:

- que no quede el mismo dato escrito de otra forma o dentro de una imagen;
- los marcadores y los ficheros adjuntos;
- los metadatos: **Archivo > Quitar metadatos al guardar**.

## Escaneados

**Herramientas > Reconocer texto** permite seleccionar, buscar y censurar el texto de una página escaneada. Necesita Tesseract:

    sudo apt install tesseract-ocr tesseract-ocr-spa tesseract-ocr-glg

Gira antes las páginas que estén del revés.

## Contraseñas y firma digital

- **Archivo > Proteger con contraseña**. Si la olvidas, no se puede recuperar el documento.
- **Herramientas > Firmar con certificado** usa tu fichero `.p12` o `.pfx`. Firma al final: cualquier cambio posterior invalida la firma.
- **Comprobar firmas digitales** dice si el documento ha cambiado y quién lo firmó. Sin conexión no se sabe si el certificado ha sido revocado.

## Exportar

En **Archivo > Exportar**: imágenes, Word, PDF comprimido, PDF aplanado (los campos y las notas quedan fijos) y PDF/A para archivar, que necesita Ghostscript. Al pasar a Word, revisa las tablas y los diseños complicados.

## Comparar y procesar por lotes

- **Comparar** enfrenta el documento abierto con otro y marca lo quitado en rojo, lo añadido en verde y lo que solo cambia de aspecto en azul.
- **Procesar por lotes** aplica lo mismo a muchos ficheros y puede guardar la receta. También desde la terminal:

      euamopdf --lote receta.json --salida carpeta *.pdf
