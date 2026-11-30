"""Client of the SiAR Web API (pure Python, no Home Assistant imports).

Source: "Manual Web API SiAR", version 2.2 (May 2025), Spanish Ministry of
Agriculture, Fisheries and Food.

1. ``Autenticacion/cifrarCadena`` encrypts the NIF and the password.
2. ``Autenticacion/obtenerToken`` turns both into a token.
3. ``Info/...`` and ``Datos/...`` take that token in the query string.

``obtenerToken`` answers with something that looks like a token even for wrong
credentials, so a login only counts once a protected request (``Info/ACCESOS``)
has worked with it.

An account may download only so many *records* ("datos") per minute and per day.
With a real account, a data query counted one per record returned (at most one per
station and day, or 48 for half-hourly data) and reading the limits counted one.
The service refuses, with HTTP 403, a query that would go over a limit, so queries
are cut to size and counted here (see ``plan`` and ``fetch``).

Every secret travels in the query string (that is how the API is designed), so
no URL may ever reach a log or an error message, and redirects are not followed.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import aiohttp

BASE_URL = "https://servicio.mapa.gob.es/siarapi/API/V1"
TIMEOUT = 30  # s
MAX_IDS = 10  # stations per data request
INVALID = -999.0  # -999: no sensor; -6999 / -99999: datalogger failure

HALF_HOURS = 48  # half-hourly records of one station in one day
RETRY_AFTER = 65.0  # s, a little over the minute of the limits

# "La presente consulta rebasaría el número máximo de datos permitidos en un minuto"
_LIMIT_WORDS = ("limite", "límite", "máximo", "maximo", "rebas", "superad", "excedid", "excede", "demasiadas")


class SiarError(Exception):
    """Base error. The text never contains URLs or credentials."""


class SiarConnectionError(SiarError):
    """The service could not be reached or is down."""


class SiarAuthError(SiarError):
    """Credentials or token rejected.

    ``definitive`` is False when the service only answered HTTP 500, which is
    what it does with an invalid token but could also be a failure of its own.
    """

    def __init__(self, message: str, *, definitive: bool = True) -> None:
        super().__init__(message)
        self.definitive = definitive


class SiarRateLimitError(SiarError):
    """Request or record limit of the account exceeded.

    ``retry_after`` is how long to wait, in seconds. ``daily`` marks the limit of
    the day.
    """

    def __init__(self, message: str, *, retry_after: float = RETRY_AFTER, daily: bool = False) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.daily = daily


class SiarResponseError(SiarError):
    """The answer is not what the manual describes."""


@dataclass(frozen=True, slots=True)
class Station:
    """One station of ``Info/ESTACIONES``."""

    code: str
    name: str
    town: str = ""
    latitude: float | None = None
    longitude: float | None = None
    altitude: float | None = None
    network: str = ""
    closed: bool = False

    def as_dict(self) -> dict[str, Any]:
        """For the config entry."""
        return {
            "name": self.name,
            "town": self.town,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "altitude": self.altitude,
            "network": self.network,
        }


@dataclass(frozen=True, slots=True)
class Reading:
    """One half-hourly or daily record of a station.

    ``time`` is the UTC end of the half hour, or UTC midnight of the day.
    """

    station: str
    time: datetime
    values: Mapping[str, float | None]


@dataclass(frozen=True, slots=True)
class Query:
    """One data request, small enough for the limits of the account."""

    codes: tuple[str, ...]
    start: date
    end: date
    hourly: bool

    @property
    def records(self) -> int:
        """Records it asks for, which is what the service counts."""
        return len(self.codes) * ((self.end - self.start).days + 1) * (HALF_HOURS if self.hourly else 1)


# JSON field (lower case) -> key used by the integration
HOURLY_FIELDS = {
    "tempmedia": "temperature",
    "humedadmedia": "humidity",
    "velviento": "wind_speed",
    "dirviento": "wind_bearing",
    "radiacion": "irradiance",
    "precipitacion": "precipitation",
    "tempsuelo1": "soil_temperature_1",
    "tempsuelo2": "soil_temperature_2",
}
DAILY_FIELDS = {
    "tempmedia": "temperature",
    "tempmax": "temperature_max",
    "tempmin": "temperature_min",
    "humedadmedia": "humidity",
    "humedadmax": "humidity_max",
    "humedadmin": "humidity_min",
    "velviento": "wind_speed",
    "velvientomax": "wind_speed_max",
    "dirviento": "wind_bearing",
    "radiacion": "radiation",
    "precipitacion": "precipitation",
    "etpmon": "et0",
    "pepmon": "effective_precipitation",
}


# --------------------------------------------------------------------- parsing


def decode(raw: bytes, charset: str | None = None) -> str:
    """Text of an answer: declared charset, else UTF-8, else Windows-1252. Never fails."""
    for encoding in (charset, "utf-8", "cp1252"):
        if not encoding:
            continue
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("latin-1")


def _lower(record: Mapping[str, Any]) -> dict[str, Any]:
    return {str(key).lower(): value for key, value in record.items()}


def number(value: Any) -> float | None:
    """A measurement, or None for blanks, sentinels and rubbish."""
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(str(value).strip().replace(",", "."))
    except ValueError:
        return None
    if not math.isfinite(result) or result <= INVALID:
        return None
    return result


def message_of(payload: Any) -> str:
    """``MensajeRespuesta`` (or similar) of an answer, empty if there is none."""
    if isinstance(payload, Mapping):
        data = _lower(payload)
        for key in ("mensajerespuesta", "message", "mensaje"):
            if isinstance(data.get(key), str):
                return data[key].strip()[:200]
    return ""


def records(payload: Any) -> list[dict[str, Any]]:
    """The list under ``datos``, keys in lower case."""
    if not isinstance(payload, Mapping):
        raise SiarResponseError("La respuesta de SiAR no es el JSON esperado")
    data = _lower(payload).get("datos")
    if data is None:
        if text := message_of(payload):
            raise _classify(200, text)
        raise SiarResponseError("La respuesta de SiAR no trae el campo «datos»")
    if isinstance(data, Mapping):
        data = [data]
    if not isinstance(data, list):
        raise SiarResponseError("El campo «datos» de SiAR no es una lista")
    if not data and (text := message_of(payload)):
        error = _classify(200, text)
        if isinstance(error, SiarAuthError | SiarRateLimitError):
            raise error  # any other note on an empty answer just means "no records"
    return [_lower(item) for item in data if isinstance(item, Mapping)]


def parse_dms(value: Any) -> float | None:
    """``391520000N`` (degrees, MM, SS.sss, hemisphere) -> decimal degrees."""
    match = re.fullmatch(r"\s*(\d{7,10})\s*([NSEWO])\s*", str(value or "").upper())
    if not match:
        return None
    digits, hemisphere = match.groups()
    digits = digits.zfill(8)
    degrees = int(digits[:-7])
    minutes = int(digits[-7:-5])
    seconds = int(digits[-5:]) / 1000
    if minutes >= 60 or seconds >= 60:
        return None
    result = degrees + minutes / 60 + seconds / 3600
    return round(-result if hemisphere in "SWO" else result, 6)


def parse_stations(payload: Any) -> list[Station]:
    """Stations of ``Info/ESTACIONES``, sorted by code."""
    found: dict[str, Station] = {}
    for item in records(payload):
        code = str(item.get("codigo") or "").strip().upper()
        if not code:
            continue
        station = Station(
            code=code,
            name=str(item.get("estacion") or code).strip(),
            town=str(item.get("termino") or "").strip(),
            latitude=parse_dms(item.get("latitud")),
            longitude=parse_dms(item.get("longitud")),
            altitude=number(item.get("altitud")),
            network=str(item.get("red_estacion") or "").strip(),
            closed=bool(item.get("fecha_baja")),
        )
        # a code listed twice (station moved): keep the one in service
        if code not in found or found[code].closed:
            found[code] = station
    return [found[code] for code in sorted(found)]


def parse_day(value: Any) -> date | None:
    """``2026-05-01T00:00:00``, ``2026-05-01`` or ``01/05/2026``."""
    text = str(value or "").strip()
    try:
        if match := re.match(r"(\d{4})-(\d{2})-(\d{2})", text):
            return date(int(match[1]), int(match[2]), int(match[3]))
        if match := re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", text):
            return date(int(match[3]), int(match[2]), int(match[1]))
    except ValueError:
        return None
    return None


def parse_readings(payload: Any, *, hourly: bool) -> list[Reading]:
    """Records of ``Datos/...``, oldest first. SiAR publishes them in UTC."""
    fields = HOURLY_FIELDS if hourly else DAILY_FIELDS
    result = []
    for item in records(payload):
        station = str(item.get("estacion") or "").strip().upper()
        day = parse_day(item.get("fecha"))
        if not station or day is None:
            continue
        when = datetime(day.year, day.month, day.day, tzinfo=UTC)
        if hourly:
            hhmm = number(item.get("hormin", item.get("horamin")))
            if hhmm is None:
                continue
            hours, minutes = divmod(int(hhmm), 100)
            if not (0 <= hours <= 24 and 0 <= minutes < 60) or (hours == 24 and minutes):
                continue
            when += timedelta(hours=hours, minutes=minutes)
        values = {key: number(item.get(field)) for field, key in fields.items()}
        if all(value is None for value in values.values()):
            continue
        result.append(Reading(station, when, values))
    return sorted(result, key=lambda r: (r.station, r.time))


def _classify(status: int, text: str) -> SiarError:
    """Error for a refused request, from its status and the server message."""
    detail = f"HTTP {status}: {text}" if text else f"HTTP {status}"
    lowered = text.lower()
    if status == 429 or (status in (200, 401, 403) and any(word in lowered for word in _LIMIT_WORDS)):
        daily = "minuto" not in lowered and any(word in lowered for word in ("día", "dia ", "diario"))
        return SiarRateLimitError(detail, daily=daily)
    if status in (401, 403):
        return SiarAuthError(detail)
    if status == 500:
        return SiarAuthError(detail, definitive=False)
    if status > 500:
        return SiarConnectionError(detail)
    if status == 200 and any(word in lowered for word in ("token", "autoriz", "permiso", "credencial", "usuario")):
        return SiarAuthError(detail)
    return SiarResponseError(detail)


# --------------------------------------------------------------------- client


class SiarClient:
    """One SiAR account."""

    def __init__(self, session: aiohttp.ClientSession, user: str, password: str, base_url: str = BASE_URL) -> None:
        self._session = session
        self._user = user
        self._password = password
        self._base = base_url.rstrip("/")
        self._token = ""
        self._secrets: set[str] = {value for value in (user, password) if len(value) >= 3}
        self._lock = asyncio.Lock()
        self.accesses: dict[str, float | None] = {}
        self._downloaded: list[tuple[float, int]] = []  # (monotonic time, records) of the last minute

    def _limit(self, key: str) -> int | None:
        value = self.accesses.get(key)
        return int(value) if value and value > 0 else None

    @property
    def records_per_minute(self) -> int | None:
        """Limit of the account, None if unknown."""
        return self._limit("maxregistrosminuto")

    @property
    def records_per_day(self) -> int | None:
        """Limit of the account, None if unknown."""
        return self._limit("maxregistrosdia")

    def _spent(self) -> int:
        """Records downloaded in the last minute."""
        now = time.monotonic()
        self._downloaded = [(when, count) for when, count in self._downloaded if now - when < 60]
        return sum(count for _, count in self._downloaded)

    def _store_accesses(self, payload: Any) -> None:
        self.accesses = self._parse_accesses(payload)
        # the account may have been used elsewhere in this minute
        used = int(self.accesses.get("registrosacumuladosminuto") or 0)
        if (extra := used - self._spent()) > 0:
            self._downloaded.append((time.monotonic(), extra))

    def _redact(self, text: str) -> str:
        for secret in sorted(self._secrets, key=len, reverse=True):
            text = text.replace(secret, "***")
        return text

    async def _get(self, path: str, params: list[tuple[str, str]]) -> Any:
        """GET one service. Returns the JSON, or the plain text of the answer."""
        try:
            async with asyncio.timeout(TIMEOUT):
                async with self._session.get(f"{self._base}/{path}", params=params, allow_redirects=False) as response:
                    status = response.status
                    text = decode(await response.read(), response.charset)
        except TimeoutError:
            raise SiarConnectionError("SiAR no responde (tiempo agotado)") from None
        except (aiohttp.ClientError, OSError) as err:
            # "from None": the original exception can carry the URL, with the secrets
            raise SiarConnectionError(f"No se puede conectar con SiAR ({type(err).__name__})") from None
        try:
            payload: Any = json.loads(text)
        except ValueError:
            payload = text.strip()
        if status != 200:
            message = message_of(payload)
            if not message and isinstance(payload, str) and not payload.startswith("<"):
                message = payload[:200]
            raise _classify(status, self._redact(message))
        return payload

    async def _auth_string(self, path: str, params: list[tuple[str, str]], what: str) -> str:
        """An answer of ``Autenticacion``: a single string without blanks."""
        try:
            payload = await self._get(path, params)
        except SiarAuthError as err:
            if not err.definitive:
                # these two services need no token: a 500 here is the server failing
                raise SiarConnectionError(str(err)) from None
            raise
        if isinstance(payload, Mapping):
            data = _lower(payload)
            payload = next((data[k] for k in ("token", "cadena", "datos") if isinstance(data.get(k), str)), message_of(data))
        value = payload.strip().strip('"') if isinstance(payload, str) else ""
        if not value:
            raise SiarAuthError(f"SiAR no devuelve {what}")
        if value.startswith("<"):
            raise SiarResponseError(f"SiAR devuelve una página web en lugar de {what}")
        if any(char.isspace() for char in value):
            raise SiarAuthError(self._redact(value[:200]))
        self._secrets.add(value)
        return value

    async def login(self) -> None:
        """Get a token and prove that it works. Raises ``SiarError``."""
        async with self._lock:
            self._token = ""
            user = await self._auth_string("Autenticacion/cifrarCadena", [("cadena", self._user)], "el usuario cifrado")
            password = await self._auth_string("Autenticacion/cifrarCadena", [("cadena", self._password)], "la contraseña cifrada")
            token = await self._auth_string("Autenticacion/obtenerToken", [("Usuario", user), ("Password", password)], "el token")
            self._store_accesses(await self._get("Info/ACCESOS", [("token", token)]))
            self._token = token

    async def ensure_login(self) -> None:
        """Log in unless there is a token already: the limits are then known."""
        if not self._token:
            await self.login()

    @staticmethod
    def _parse_accesses(payload: Any) -> dict[str, float | None]:
        items = records(payload)
        if not items or "maxaccesosdia" not in items[0]:
            raise SiarResponseError("SiAR no devuelve los límites de la cuenta")
        return {key: number(value) for key, value in items[0].items()}

    async def _protected(self, path: str, params: list[tuple[str, str]]) -> Any:
        """A request with token; logs in again once if the token is refused."""
        if self._token:
            try:
                return await self._get(path, [("token", self._token), *params])
            except SiarAuthError:
                pass  # expired token: get another one
        await self.login()
        try:
            return await self._get(path, [("token", self._token), *params])
        except SiarAuthError as err:
            if err.definitive:
                raise
            # the token has just worked: a 500 here is the service, not the credentials
            raise SiarConnectionError(str(err)) from None

    async def refresh_accesses(self) -> dict[str, float | None]:
        """Usage and limits of the account."""
        self._store_accesses(await self._protected("Info/ACCESOS", []))
        return self.accesses

    async def stations(self) -> list[Station]:
        """Stations known to the service."""
        result = parse_stations(await self._protected("Info/ESTACIONES", []))
        if not result:
            raise SiarResponseError("SiAR no devuelve ninguna estación")
        return result

    def plan(self, codes: Iterable[str], start: date, end: date, *, hourly: bool) -> list[Query]:
        """Cut a download into queries that fit in the limit per minute.

        Whole periods of several stations when possible; else one day at a time,
        newest first. The smallest query is one station and one day.
        """
        wanted = sorted({code.upper() for code in codes})
        if not wanted:
            return []
        limit = self.records_per_minute
        per_day = HALF_HOURS if hourly else 1
        days = (end - start).days + 1
        if limit is None or per_day * days <= limit:
            periods = [(start, end)]
        else:
            periods = [(end - timedelta(days=back), end - timedelta(days=back)) for back in range(days)]
        queries = []
        for first_day, last_day in periods:
            size = MAX_IDS
            if limit is not None:
                size = max(1, min(size, limit // (per_day * ((last_day - first_day).days + 1))))
            for first in range(0, len(wanted), size):
                queries.append(Query(tuple(wanted[first : first + size]), first_day, last_day, hourly))
        return queries

    async def fetch(self, query: Query) -> list[Reading]:
        """Records of one query.

        Raises ``SiarRateLimitError`` without asking if it would not fit in what is
        left of this minute. With nothing spent the service decides: ``records`` is
        the most a query can bring, and it may count less.
        """
        await self.ensure_login()
        limit = self.records_per_minute
        if limit is not None and (spent := self._spent()) and spent + query.records > limit:
            now = time.monotonic()
            freed = 0
            wait = RETRY_AFTER
            for when, count in self._downloaded:
                freed += count
                if spent - freed == 0 or spent - freed + query.records <= limit:
                    wait = max(1.0, 60 - (now - when)) + 5
                    break
            raise SiarRateLimitError(f"Límite de tu cuenta: {limit} datos por minuto", retry_after=wait)
        path = f"Datos/{'Horarios' if query.hourly else 'Diarios'}/ESTACION"
        params = [("Id", code) for code in query.codes]
        params += [("FechaInicial", query.start.isoformat()), ("FechaFinal", query.end.isoformat())]
        if not query.hourly:
            params.append(("DatosCalculados", "true"))
        readings = parse_readings(await self._protected(path, params), hourly=query.hourly)
        self._downloaded.append((time.monotonic(), query.records))
        return [reading for reading in readings if reading.station in query.codes]

    async def readings(self, codes: Iterable[str], start: date, end: date, *, hourly: bool) -> list[Reading]:
        """Half-hourly (``hourly``) or daily records of several stations."""
        await self.ensure_login()
        result: list[Reading] = []
        for query in self.plan(codes, start, end, hourly=hourly):
            result.extend(await self.fetch(query))
        return result
