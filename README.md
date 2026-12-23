# euamopdf

Editor de PDF de escritorio para Linux que funciona **completamente sin conexión**: tus documentos no salen del equipo.

![Ventana de euamopdf](docs/ventana.png)

Es un proyecto personal, publicado por si le sirve a alguien. Permite:

- ver, combinar, dividir, reordenar, girar, duplicar, eliminar y extraer páginas;
- numerar páginas, poner encabezado y pie, y marca de agua;
- rellenar formularios, resaltar, subrayar, tachar, poner notas, escribir, dibujar y firmar con una imagen;
- cambiar el texto y las imágenes que ya tiene el PDF, y censurar eliminando de verdad lo que hay debajo;
- poner enlaces y editar los marcadores;
- proteger con contraseña y quitar los metadatos;
- abrir imágenes y documentos de oficina (estos, con LibreOffice instalado) como PDF;
- exportar a imágenes, a Word, a PDF comprimido o aplanado y a PDF/A;
- reconocer el texto de páginas escaneadas (OCR);
- firmar con certificado (`.p12`) y comprobar firmas;
- crear campos de formulario;
- buscar, censurar todas las apariciones de un texto e imprimir;
- comparar dos documentos;
- procesar muchos ficheros con una misma receta.

El [manual](src/euamopdf/ui/manual.md) también se abre dentro de la aplicación con F1.

## Instalar

Para Linux de 64 bits con glibc 2.35 o posterior (Ubuntu 22.04, Mint 21, Debian 12…). Descarga el paquete desde [Releases](https://github.com/manu-pc/euamopdf/releases). También puedes crearlo con `packaging/build.sh`, que lo deja en `dist/`.

- **Ubuntu, Mint, Debian:** `sudo apt install ./euamopdf_0.1.0_amd64.deb`
- **Otras, o sin permisos de administrador:** descomprime el `.tar.gz` y ejecuta `./instalar.sh`. Se quita con `./instalar.sh --quitar`.

`euamopdf --comprobar` prueba cada función en tu equipo. Para que los PDF se abran siempre con euamopdf, elígelo en «Abrir con» desde el gestor de ficheros.

## Ejecutar desde el código

Necesita [uv](https://docs.astral.sh/uv/) y, en X11, la librería `libxcb-cursor0`.

```
uv run euamopdf [fichero.pdf ...]
```

Programas opcionales, que se usan si están instalados:

| Para | Hace falta |
|---|---|
| Reconocer texto | Tesseract: `sudo apt install tesseract-ocr tesseract-ocr-spa tesseract-ocr-glg` |
| Abrir documentos de oficina | LibreOffice |
| Crear PDF/A | Ghostscript |

Las recetas de los lotes también sirven sin abrir la ventana:

```
uv run euamopdf --lote receta.json --salida carpeta fichero.pdf ...
```

## Pruebas

```
uv run pytest
```

## Licencia

AGPL-3.0-or-later.
