# euamopdf

Editor de PDF de escritorio para Linux que funciona **completamente sin conexión**: tus documentos no salen del equipo.

En desarrollo. Por ahora permite ver, combinar, dividir, reordenar, girar, duplicar, eliminar y extraer páginas. El resto del plan está en [PLAN.md](PLAN.md).

## Ejecutar

Necesita [uv](https://docs.astral.sh/uv/) y, en X11, la librería `libxcb-cursor0`.

```
uv run euamopdf [fichero.pdf ...]
```

## Pruebas

```
uv run pytest
```

## Licencia

AGPL-3.0-or-later.
