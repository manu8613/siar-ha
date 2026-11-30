# Estado

Actualizado: 2026-11-30 · versión 0.1.1 (rama `claude/limites-datos`)

## Hecho
- v0.1.0 publicada (PR #1 fusionado; CI de `main` en verde, incluida la validación HACS).
- 0.1.1: límites de datos de la API (clasificación del error, consultas troceadas, caché y espera).
- 101 pruebas en verde con Home Assistant 2026.8.0 y 2026.10.4.
- Recorrido en Home Assistant 2026.11.3 con un SiAR simulado limitado a 100 datos por minuto: aviso en el
  alta, tres estaciones descargadas por turnos y ninguna consulta rechazada después del alta.
- 2026-11-30: `pip-audit` sin vulnerabilidades conocidas en las librerías de Home Assistant 2026.11.3.

## Comprobado con una cuenta real (0.1.0)
- Identificación, `Info/ACCESOS` y lista de estaciones.
- La primera consulta de datos (3 días de medias horas de una estación) se rechazó con HTTP 403
  «La presente consulta rebasaría el número máximo de datos permitidos en un minuto».

## Sin verificar
- Descarga de datos con una cuenta real: formato de los registros, cómo cuenta el servicio los datos,
  caducidad del token y retraso de publicación.
- Los límites reales de la cuenta (0.1.1 los muestra al elegir estaciones).
- El kit de pruebas (`pytest-homeassistant-custom-component` 0.13.375) llega a 2026.10.4 y no arranca
  forzándolo a 2026.11.3.

## Pendiente / próximo paso
1. Fusionar el PR de 0.1.1 (la fusión publica la release).
2. Actualizar en Home Assistant (con copia de seguridad previa), anotar los límites que muestra la
   pantalla y ajustar lo que haga falta.
3. Valorar proponer el icono a `home-assistant/brands` si la tienda lo pide.

## Notas
- Mínimo 2026.11.0: las anteriores incluyen versiones de librerías con vulnerabilidades publicadas.
- La antigua API con clave (`/apisiar/API/v1`) respondía 404 al crear la integración.
- Límites: el manual v1.0 los cuenta en registros (48 medias horas por estación y día) y los fija por cliente.
