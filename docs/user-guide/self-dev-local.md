# Autoedición local de Ultrón

Ultrón puede proponer cambios de código e interfaz usando Ollama local. Trabaja en una copia Git separada, muestra un diff y conserva respaldos para aplicar o revertir fuera de la aplicación.

## Requisitos

- Ollama en ejecución con `ultron-selfdev:4b` u otro modelo configurado en `ULTRON_SELF_DEV_MODEL`.
- Contexto del modelo de al menos 65.536 tokens; el preflight consulta `/api/show`.
- Python de validación con `pytest` y `ruff`. Se puede elegir con `ULTRON_DEV_PYTHON`.
- Para cambios de interfaz, Node.js/npm y las dependencias ya instaladas en `frontend/node_modules`. `ULTRON_DEV_NODE_MODULES` permite indicar otra copia de esas dependencias.

`ULTRON_DEV_OLLAMA` debe apuntar a Ollama en `127.0.0.1`, `localhost` o `::1`. La autoedición no envía código a OmniRoute. El modelo solo devuelve texto estructurado; no recibe una terminal ni permisos para instalar paquetes.

## Preparar y validar un cambio

1. Pide a Ultrón la mejora. `self_dev start` guarda una instantánea Git del estado actual y presenta un plan.
2. Di `go` para que proponga ediciones en la copia. El host exige coincidencias exactas con el código existente, rechaza rutas protegidas y revisa el diff completo.
3. Di `muestra el diff` para abrirlo. Ruff y la validación de sintaxis se ejecutan sin ejecutar las pruebas propuestas.
4. Después de revisar el código, di exactamente `autorizo ejecutar las pruebas de este cambio`. Esas pruebas ejecutan código con los permisos de tu usuario; Windows no ofrece un sandbox instalado para esta función. El host usa un perfil y variables de entorno temporales, pero esa medida por sí sola no impide que el código lea archivos accesibles al usuario.
5. Si la validación pasa, la tarea queda en `done` en una rama local. No se incorpora al programa en ejecución.

Los cambios de interfaz se compilan en otra copia. El build y sus hashes quedan ligados a la tarea; el actualizador comprueba que no hayan cambiado antes de aplicarlos.

## Aplicar o revertir

Cierra Ultrón desde el icono de la bandeja. Luego ejecuta desde la carpeta del proyecto activo:

```powershell
.\.venv\Scripts\python.exe scripts\apply_self_dev_offline.py apply
```

El actualizador verifica que Ultrón esté cerrado, que los archivos activos no hayan cambiado desde la instantánea y que la copia coincida con el commit validado. Respalda el código y, si corresponde, los archivos compilados de interfaz; después reinicia Ultrón. Para revertir, cierra Ultrón y ejecuta:

```powershell
.\.venv\Scripts\python.exe scripts\apply_self_dev_offline.py rollback
```

Los trabajos quedan en `OpenUltronData/self-dev/jobs/<id>` y sus diffs en `OpenUltronData/self-dev/reviews`. Los respaldos aplicados están en `OpenUltronData/self-dev/applied-backups/<id>`. Conserva esas carpetas para poder revertir. El host rechaza cambios a secretos, arranque, permisos, registros, dependencias y controles de seguridad.

## Comprobación realizada

En la copia de laboratorio, una tarea real llegó a `done`: el modelo propuso una prueba, el diff fue revisado, y pasaron Ruff, sintaxis y 38 pruebas Python. El build actual de interfaz pasó en una copia separada. El rendimiento y la calidad de otras tareas dependerán del modelo local y del tamaño del cambio; una tarea que falle queda en su copia y no se aplica.
