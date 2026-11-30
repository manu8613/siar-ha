# Cambios

## [0.2.0] - 2026-11-30

- Acción nueva `siar.get_readings`: entrega las medias horas de una estación que la integración ya tiene
  descargadas, para automatizaciones y otras integraciones. No hace ninguna consulta a SiAR.

## [0.1.2] - 2026-11-30

- La lista de estaciones se pide una vez al día: pedirla parece gastar el límite de datos por minuto, y la
  comprobación que venía justo después salía rechazada.
- Si el límite no permite comprobar las estaciones, se añaden sin pedir que se envíe dos veces.
- Corregido: un alta dejada a medias (por ejemplo, al recargar la página) impedía empezar otra.

## [0.1.1] - 2026-11-30

- Corregido: al añadir estaciones, el aviso de SiAR «La presente consulta rebasaría el número máximo de datos
  permitidos en un minuto» se mostraba como credenciales no aceptadas.
- Mucho menos consumo de datos: las estaciones se comprueban con datos diarios y en cada consulta solo se
  piden las medias horas que faltan.
- Las consultas se ajustan al límite por minuto de la cuenta; lo que no cabe se descarga después, y el
  intervalo se alarga si el límite diario lo exige.
- Un límite alcanzado ya no impide añadir la integración ni provoca que se pida de nuevo la contraseña.
- Si SiAR rechaza una consulta de datos con las credenciales ya verificadas, se indica así.
- Las pantallas de estaciones muestran los límites de la cuenta; el sensor de peticiones añade el límite
  de datos por minuto y el intervalo usado.

## [0.1.0] - 2026-11-27

Primera versión.

- Alta desde la interfaz con comprobación real de las credenciales de la API SiAR (v2.2).
- Selección de una o varias estaciones, ordenadas por distancia, con comprobación de que tienen datos.
- Entidad del tiempo y sensores por estación (última media hora, lluvia de hoy y último día con ET0).
- Sensor de peticiones consumidas, nueva identificación, cambio de estaciones e intervalo, y diagnósticos
  sin credenciales.
