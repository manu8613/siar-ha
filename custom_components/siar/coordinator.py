"""Download of the selected stations."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import HALF_HOURS, Query, Reading, SiarAuthError, SiarClient, SiarError, SiarRateLimitError
from .const import (
    AUTH_FAILURES_BEFORE_REAUTH,
    CONF_INTERVAL,
    CONF_STATIONS,
    DAILY_DAYS_BACK,
    DAILY_REFRESH,
    DEFAULT_INTERVAL,
    DOMAIN,
    HOURLY_DAYS_BACK,
    QUOTA_SHARE,
    STALE_AFTER,
    STALLS_BEFORE_WARNING,
)

_LOGGER = logging.getLogger(__name__)

type SiarConfigEntry = ConfigEntry[SiarCoordinator]


@dataclass(slots=True)
class StationData:
    """What is known about one station."""

    latest: Reading | None = None  # newest half hour, None if older than STALE_AFTER
    last_time: datetime | None = None  # time of the newest half hour, however old
    rain_today: float | None = None  # mm since ``rain_since``, None without records of today
    rain_since: datetime | None = None  # local midnight that starts the sum
    day: Reading | None = None  # newest complete day


@dataclass(slots=True)
class SiarData:
    """Result of one refresh."""

    stations: dict[str, StationData] = field(default_factory=dict)
    accesses: dict[str, float | None] = field(default_factory=dict)


def summarize(codes: list[str], hourly: list[Reading], daily: list[Reading], now: datetime) -> dict[str, StationData]:
    """Newest half hour, today's rain and newest complete day of each station."""
    local_midnight = dt_util.start_of_local_day(dt_util.as_local(now))
    result: dict[str, StationData] = {}
    for code in codes:
        data = StationData()
        half_hours = sorted((r for r in hourly if r.station == code and r.time <= now + timedelta(minutes=30)), key=lambda r: r.time)
        if half_hours:
            data.last_time = half_hours[-1].time
            if now - data.last_time <= STALE_AFTER:
                data.latest = half_hours[-1]
        # a record covers the half hour that ends at its time: midnight belongs to yesterday
        rain = [
            r.values["precipitation"]
            for r in {r.time: r for r in half_hours}.values()
            if r.time > local_midnight and r.values.get("precipitation") is not None
        ]
        if rain:
            data.rain_today = round(sum(rain), 2)
            data.rain_since = local_midnight
        days = sorted((r for r in daily if r.station == code and r.time.date() < now.date()), key=lambda r: r.time)
        if days:
            data.day = days[-1]
        result[code] = data
    return result


class SiarCoordinator(DataUpdateCoordinator[SiarData]):
    """One account, several stations, within the limits of the account.

    A refresh is a queue of queries. When the limit per minute does not allow all
    of them, what has arrived is published and the rest follows a little later.
    """

    config_entry: SiarConfigEntry

    def __init__(self, hass: HomeAssistant, entry: SiarConfigEntry, client: SiarClient) -> None:
        self.configured_interval = timedelta(minutes=entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL))
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=self.configured_interval,
        )
        self.client = client
        self.account_device_id = ""  # filled in before the platforms are set up
        self.codes: list[str] = sorted(entry.options.get(CONF_STATIONS, {}))
        self._hourly: dict[tuple[str, datetime], Reading] = {}
        self._daily: dict[tuple[str, datetime], Reading] = {}
        self._daily_at: datetime | None = None
        self._pending: list[Query] = []
        self._stalls = 0
        self._auth_failures = 0

    def normal_interval(self) -> timedelta:
        """The chosen interval, longer if the daily limit of records asks for it."""
        limit = self.client.records_per_day
        if limit is None:
            return self.configured_interval
        # worst case: each refresh counts a whole day of every station
        minutes = min(1440, math.ceil(len(self.codes) * HALF_HOURS * 1440 / (limit * QUOTA_SHARE)))
        return max(self.configured_interval, timedelta(minutes=minutes))

    def _plan(self, now: datetime) -> list[Query]:
        """What is missing: half hours from the newest day held, daily records now and then."""
        today = now.date()
        have_today = {code for code, when in self._hourly if when.date() >= today}
        queries = self.client.plan([c for c in self.codes if c in have_today], today, today, hourly=True)
        missing = [c for c in self.codes if c not in have_today]
        queries += self.client.plan(missing, today - timedelta(days=HOURLY_DAYS_BACK), today, hourly=True)
        # last: the current weather matters more
        if self._daily_at is None or now - self._daily_at >= DAILY_REFRESH or self._daily_at.date() != today:
            queries += self.client.plan(self.codes, today - timedelta(days=DAILY_DAYS_BACK), today, hourly=False)
            self._daily_at = now
        return queries

    def half_hours(self, code: str) -> list[Reading]:
        """Half-hourly records held for a station, oldest first."""
        return sorted((r for (station, _), r in self._hourly.items() if station == code), key=lambda r: r.time)

    def _forget_plan(self) -> None:
        self._pending = []
        self._daily_at = None
        self.update_interval = self.normal_interval()

    async def _download(self, now: datetime) -> SiarRateLimitError | None:
        """Run the queue. Returns the limit that stopped it, if any."""
        done = 0
        try:
            if not self._pending:
                await self.client.ensure_login()
                self._pending = self._plan(now)
            while self._pending:
                query = self._pending[0]
                cache = self._hourly if query.hourly else self._daily
                cache.update({(r.station, r.time): r for r in await self.client.fetch(query)})
                self._pending.pop(0)
                done += 1
        except SiarRateLimitError as err:
            self._stalls = 0 if done else self._stalls + 1
            return err
        self._stalls = 0
        return None

    async def _async_update_data(self) -> SiarData:
        now = dt_util.utcnow()
        try:
            limited = await self._download(now)
        except SiarAuthError as err:
            self._forget_plan()
            self._auth_failures += 1
            if err.definitive or self._auth_failures >= AUTH_FAILURES_BEFORE_REAUTH:
                raise ConfigEntryAuthFailed(f"SiAR rechaza las credenciales: {err}") from None
            raise UpdateFailed(f"SiAR rechaza la petición: {err}") from None
        except SiarError as err:
            self._forget_plan()
            raise UpdateFailed(str(err)) from None
        self._auth_failures = 0

        normal = self.normal_interval()
        if limited is None:
            self.update_interval = normal
            try:
                accesses = await self.client.refresh_accesses()
            except SiarError as err:  # only informative: never lose the weather data over it
                _LOGGER.debug("No se pueden leer los límites de la cuenta: %s", err)
                accesses = {}
        else:
            wait = normal
            if not limited.daily:
                # wait longer each time that nothing at all gets through
                wait = min(normal, timedelta(seconds=limited.retry_after * 2 ** max(self._stalls - 1, 0)))
            self.update_interval = wait
            level = logging.WARNING if limited.daily or self._stalls == STALLS_BEFORE_WARNING else logging.DEBUG
            _LOGGER.log(
                level,
                "Descarga aplazada %s s por los límites de SiAR (datos por minuto: %s; por día: %s): %s",
                int(wait.total_seconds()),
                self.client.records_per_minute,
                self.client.records_per_day,
                limited,
            )
            accesses = self.client.accesses

        today = now.date()
        self._hourly = {k: r for k, r in self._hourly.items() if k[1].date() >= today - timedelta(days=HOURLY_DAYS_BACK + 1)}
        self._daily = {k: r for k, r in self._daily.items() if k[1].date() >= today - timedelta(days=DAILY_DAYS_BACK + 1)}
        return SiarData(summarize(self.codes, list(self._hourly.values()), list(self._daily.values()), now), accesses)
