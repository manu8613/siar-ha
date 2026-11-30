# Estado

Actualizado: 2026-11-30 · versión 0.1.2 (rama `claude/lista-estaciones`)

## Hecho
- v0.1.0 y v0.1.1 publicadas (PR #1 y #2).
- 0.1.2: lista de estaciones guardada un día, alta sin segundo envío y alta abandonada que ya no bloquea.
- 104 pruebas en verde con Home Assistant 2026.8.0 y 2026.10.4.
- Recorrido en Home Assistant 2026.11.3 con un SiAR simulado en el que la lista de estaciones gasta el límite:
  alta con un solo envío y datos pocos minutos después.

## Comprobado con una cuenta real
- Identificación, `Info/ACCESOS` y lista de estaciones.
- `Datos/Diarios` y `Datos/Horarios` de una estación: formato de los registros (el que espera la integración);
  los campos sin sonda llegan como `null`.
- El contador de datos sube uno por registro devuelto y uno por cada lectura de `Info/ACCESOS`.
- El límite por minuto de la cuenta es bajo; durante una prueba otro programa gastó casi todo.

## Sin verificar
- Que `Info/ESTACIONES` cuente como datos (se deduce: las consultas hechas justo después salían rechazadas).
- La integración completa descargando datos con una cuenta real, la caducidad del token y el retraso de publicación.
- El kit de pruebas (`pytest-homeassistant-custom-component` 0.13.375) llega a 2026.10.4 y no arranca
  forzándolo a 2026.11.3.

## Pendiente / próximo paso
1. Fusionar el PR de 0.1.2 (la fusión publica la release).
2. Instalar (con copia de seguridad previa) y comprobar que llegan los datos.
3. Valorar proponer el icono a `home-assistant/brands` si la tienda lo pide.

## Notas
- Mínimo 2026.11.0: las anteriores incluyen versiones de librerías con vulnerabilidades publicadas.
- La antigua API con clave (`/apisiar/API/v1`) respondía 404 al crear la integración.
- Límites: el manual v1.0 los cuenta en registros (48 medias horas por estación y día) y los fija por cliente.
