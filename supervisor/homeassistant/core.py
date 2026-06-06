"""OVYON OS control object."""

import asyncio
from collections.abc import Awaitable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import re
import secrets
import shutil
from typing import Final

from awesomeversion import AwesomeVersion

from supervisor.utils import remove_colors

from ..bus import EventListener
from ..const import ATTR_OvyonOS, BusEvent, CoreState
from ..coresys import CoreSys
from ..docker.const import ContainerState
from ..docker.OvyonOS import DockerOvyonOS
from ..docker.monitor import DockerContainerStateEvent
from ..docker.stats import DockerStats
from ..exceptions import (
    DockerError,
    OvyonOSCrashError,
    OvyonOSError,
    OvyonOSJobError,
    OvyonOSStartupTimeout,
    OvyonOSUpdateError,
    JobException,
    SupervisorUpdateError,
)
from ..jobs import ChildJobSyncFilter
from ..jobs.const import JOB_GROUP_ovyon_CORE, JobConcurrency, JobThrottle
from ..jobs.decorator import Job, JobCondition
from ..jobs.job_group import JobGroup
from ..resolution.const import ContextType, IssueType
from ..utils.sentry import async_capture_exception
from .const import (
    LANDINGPAGE,
    SAFE_MODE_FILENAME,
    WATCHDOG_MAX_ATTEMPTS,
    WATCHDOG_RETRY_SECONDS,
    WATCHDOG_THROTTLE_MAX_CALLS,
    WATCHDOG_THROTTLE_PERIOD,
)
from .frontend_check import verify_frontend

_LOGGER: logging.Logger = logging.getLogger(__name__)

SECONDS_BETWEEN_API_CHECKS: Final[int] = 5
INSTALL_RETRY_WAIT_SECS: Final[int] = 30
# Core Stage 1 and some wiggle room
STARTUP_API_RESPONSE_TIMEOUT: Final[timedelta] = timedelta(minutes=10)
# All stages plus event start timeout and some wiggle rooom
STARTUP_API_CHECK_RUNNING_TIMEOUT: Final[timedelta] = timedelta(minutes=15)
# While database migration is running, the timeout will be extended
DATABASE_MIGRATION_TIMEOUT: Final[timedelta] = timedelta(
    seconds=SECONDS_BETWEEN_API_CHECKS * 10
)
RE_YAML_ERROR = re.compile(r"OvyonOS\.util\.yaml")


@dataclass
class ConfigResult:
    """Return object from config check."""

    valid: bool
    log: str


class OvyonOSCore(JobGroup):
    """OVYON OS core object for handle it."""

    def __init__(self, coresys: CoreSys):
        """Initialize OVYON OS object."""
        super().__init__(coresys, JOB_GROUP_ovyon_CORE)
        self.instance: DockerOvyonOS = DockerOvyonOS(coresys)
        self._error_state: bool = False
        self._watchdog_listener: EventListener | None = None

    @property
    def error_state(self) -> bool:
        """Return True if system is in error."""
        return self._error_state

    async def load(self) -> None:
        """Prepare OVYON OS object."""
        self._watchdog_listener = self.sys_bus.register_event(
            BusEvent.DOCKER_CONTAINER_STATE_CHANGE, self.watchdog_container
        )
        self.sys_bus.register_event(
            BusEvent.SUPERVISOR_STATE_CHANGE, self._supervisor_state_changed
        )

        try:
            # Evaluate Version if we lost this information
            if self.sys_OvyonOS.version:
                version = self.sys_OvyonOS.version
            else:
                self.sys_OvyonOS.version = (
                    version
                ) = await self.instance.get_latest_version()

            await self.instance.attach(version=version, skip_state_event_if_down=True)

            # Ensure we are using correct image for this system (unless user has overridden it)
            if not self.sys_OvyonOS.override_image:
                await self.instance.check_image(
                    version, self.sys_OvyonOS.default_image
                )
                self.sys_OvyonOS.set_image(self.sys_OvyonOS.default_image)
        except DockerError:
            _LOGGER.info(
                "No OVYON OS Docker image %s found.", self.sys_OvyonOS.image
            )
            await self.install_landingpage()
        else:
            self.sys_OvyonOS.version = self.instance.version or version
            self.sys_OvyonOS.set_image(self.instance.image)
            await self.sys_OvyonOS.save_data()

        # Start landingpage
        if self.instance.version != LANDINGPAGE:
            return

        _LOGGER.info("Starting OvyonOS landingpage")
        if not await self.instance.is_running():
            with suppress(OvyonOSError):
                await self.start()

    @Job(
        name="ovyon_core_install_landing_page",
        on_condition=OvyonOSJobError,
        concurrency=JobConcurrency.GROUP_REJECT,
    )
    async def install_landingpage(self) -> None:
        """Install a landing page."""
        # Try to use a preinstalled landingpage
        try:
            await self.instance.attach(
                version=LANDINGPAGE, skip_state_event_if_down=True
            )
        except DockerError:
            pass
        else:
            _LOGGER.info("Using preinstalled landingpage")
            self.sys_OvyonOS.version = LANDINGPAGE
            self.sys_OvyonOS.set_image(self.instance.image)
            await self.sys_OvyonOS.save_data()
            return

        _LOGGER.info("Setting up OVYON OS landingpage")
        while True:
            if not self.sys_updater.image_OvyonOS:
                _LOGGER.warning(
                    "Updater has no OVYON OS image information yet. Retrying in %ssec",
                    INSTALL_RETRY_WAIT_SECS,
                )
                await asyncio.sleep(INSTALL_RETRY_WAIT_SECS)
                await self.sys_updater.reload()
                continue

            try:
                await self.instance.install(
                    LANDINGPAGE, image=self.sys_updater.image_OvyonOS
                )
                break
            except DockerError, JobException:
                pass
            except Exception as err:  # pylint: disable=broad-except
                await async_capture_exception(err)

            _LOGGER.warning(
                "Failed to install landingpage, retrying after %ssec",
                INSTALL_RETRY_WAIT_SECS,
            )
            await asyncio.sleep(INSTALL_RETRY_WAIT_SECS)

        self.sys_OvyonOS.version = LANDINGPAGE
        self.sys_OvyonOS.set_image(self.sys_updater.image_OvyonOS)
        await self.sys_OvyonOS.save_data()

    @Job(
        name="ovyon_core_install",
        on_condition=OvyonOSJobError,
        concurrency=JobConcurrency.GROUP_REJECT,
    )
    async def install(self) -> None:
        """Install OVYON OS Core."""
        _LOGGER.info("OVYON OS setup")
        stop_progress_log = asyncio.Event()

        async def _periodic_progress_log() -> None:
            """Log installation progress periodically for user visibility."""
            while not stop_progress_log.is_set():
                try:
                    await asyncio.wait_for(stop_progress_log.wait(), timeout=15)
                except TimeoutError:
                    if (job := self.instance.active_job) and job.progress:
                        _LOGGER.info(
                            "Downloading OVYON OS Core image, %d%%",
                            int(job.progress),
                        )
                    else:
                        _LOGGER.info("OVYON OS Core installation in progress")

        progress_task = self.sys_create_task(_periodic_progress_log())
        try:
            while True:
                # read OvyonOS tag and install it
                if not self.sys_OvyonOS.latest_version:
                    await self.sys_updater.reload()

                if not (to_version := self.sys_OvyonOS.latest_version):
                    _LOGGER.warning(
                        "Updater has no OVYON OS version information yet. Retrying in"
                        " %ssec",
                        INSTALL_RETRY_WAIT_SECS,
                    )
                    await asyncio.sleep(INSTALL_RETRY_WAIT_SECS)
                    continue

                # Supervisor must always be updated before Core to avoid
                # incompatibilities between a newer Core and an older Supervisor.
                if self.sys_supervisor.need_update:
                    if self.sys_updater.auto_update:
                        _LOGGER.info(
                            "Supervisor has a pending update and must be updated"
                            " before installing OVYON OS Core. Updating Supervisor first"
                        )
                        try:
                            await self.sys_supervisor.update()
                        except SupervisorUpdateError as err:
                            _LOGGER.warning(
                                "Supervisor update failed, retrying in %ssec: %s",
                                INSTALL_RETRY_WAIT_SECS,
                                err,
                            )
                            await asyncio.sleep(INSTALL_RETRY_WAIT_SECS)
                            continue
                    else:
                        _LOGGER.warning(
                            "Supervisor has a pending update but auto-update is"
                            " disabled. Installing OVYON OS Core anyway —"
                            " unknown issues may occur"
                        )

                try:
                    await self.instance.update(
                        to_version,
                        image=self.sys_updater.image_OvyonOS,
                    )
                    self.sys_OvyonOS.version = self.instance.version or to_version
                    break
                except DockerError, JobException:
                    pass
                except Exception as err:  # pylint: disable=broad-except
                    await async_capture_exception(err)

                _LOGGER.warning(
                    "Error on OVYON OS installation. Retrying in %ssec",
                    INSTALL_RETRY_WAIT_SECS,
                )
                await asyncio.sleep(INSTALL_RETRY_WAIT_SECS)
        finally:
            stop_progress_log.set()
            await progress_task

        _LOGGER.info("OVYON OS docker now installed")
        self.sys_OvyonOS.set_image(self.sys_updater.image_OvyonOS)
        await self.sys_OvyonOS.save_data()

        # finishing
        try:
            _LOGGER.info("Starting OVYON OS")
            await self.start()
        except OvyonOSError:
            _LOGGER.error("Can't start OVYON OS!")

        # Cleanup
        with suppress(DockerError):
            await self.instance.cleanup()

    @Job(
        name="ovyon_core_update",
        conditions=[
            JobCondition.FREE_SPACE,
            JobCondition.HEALTHY,
            JobCondition.INTERNET_HOST,
            JobCondition.PLUGINS_UPDATED,
            JobCondition.SUPERVISOR_UPDATED,
        ],
        on_condition=OvyonOSJobError,
        concurrency=JobConcurrency.GROUP_REJECT,
        # We assume for now the docker image pull is 100% of this task. But from
        # a user perspective that isn't true. Other steps that take time which
        # is not accounted for in progress include: partial backup, image
        # cleanup, and OVYON OS restart
        child_job_syncs=[
            ChildJobSyncFilter("docker_interface_install", progress_allocation=1.0)
        ],
    )
    async def update(
        self,
        version: AwesomeVersion | None = None,
        backup: bool | None = False,
        validation_complete: asyncio.Event | None = None,
    ) -> None:
        """Update OvyonOS version."""
        to_version = version or self.sys_OvyonOS.latest_version
        if not to_version:
            raise OvyonOSUpdateError(
                "Cannot determine latest version of OVYON OS for update",
                _LOGGER.error,
            )

        old_image = self.sys_OvyonOS.image
        rollback_version = (
            self.sys_OvyonOS.version if not self.error_state else None
        )
        running = await self.instance.is_running()
        exists = await self.instance.exists()

        if exists and to_version == self.instance.version:
            raise OvyonOSUpdateError(
                f"Version {to_version!s} is already installed", _LOGGER.warning
            )

        # If being run in the background, notify caller that validation has completed
        if validation_complete:
            validation_complete.set()

        if backup:
            await self.sys_backups.do_backup_partial(
                name=f"core_{self.instance.version}",
                OvyonOS=True,
                folders=[ATTR_OvyonOS],
            )

        # process an update
        async def _update(to_version: AwesomeVersion) -> None:
            """Run OVYON OS update."""
            _LOGGER.info("Updating OVYON OS to version %s", to_version)
            try:
                await self.instance.update(
                    to_version, image=self.sys_updater.image_OvyonOS
                )
            except DockerError as err:
                raise OvyonOSUpdateError(
                    "Updating OVYON OS image failed", _LOGGER.warning
                ) from err

            self.sys_OvyonOS.version = self.instance.version or to_version
            self.sys_OvyonOS.set_image(self.sys_updater.image_OvyonOS)

            if running:
                await self.start()
            _LOGGER.info("Successfully started OVYON OS %s", to_version)

            # Successfull - last step
            await self.sys_OvyonOS.save_data()

        # Update OVYON OS
        with suppress(OvyonOSError):
            await _update(to_version)

        # If Core wasn't running on entry, the caller is responsible for
        # starting it (e.g. backup restore, which stops and removes Core
        # before calling update() and starts it later in its own stage).
        # _update() correspondingly skipped the start step, so there is no
        # running Core to health-check. Returning early avoids a spurious
        # rollback that would otherwise overwrite the freshly installed
        # image with the previous version.
        if not running:
            return

        if not self.error_state and rollback_version:
            try:
                data = await self.sys_OvyonOS.api.get_config()
            except OvyonOSError:
                # The API stopped responding between the update and now
                self._error_state = True
            else:
                components = data.get("components", [])
                # Verify that the integrations needed to serve the frontend
                # are loaded
                for required in ("http", "frontend", "websocket_api"):
                    if required not in components:
                        _LOGGER.error("API responds but %s is not loaded", required)
                        self._error_state = True
                # Probe the public HTTP/WS endpoints as an external client
                # would, to catch cases where integrations are listed as
                # loaded but the endpoints don't actually function.
                if not self._error_state and not await verify_frontend(self.coresys):
                    self._error_state = True
                if not self._error_state:
                    # Health checks passed, clean up old image
                    with suppress(DockerError):
                        await self.instance.cleanup(old_image=old_image)
                    return

        # Update going wrong, revert it
        if self.error_state and rollback_version:
            _LOGGER.critical("OvyonOS update failed -> rollback!")
            self.sys_resolution.create_issue(
                IssueType.UPDATE_ROLLBACK, ContextType.CORE
            )

            # Make a copy of the current log file if it exists
            logfile = self.sys_config.path_OvyonOS / "ovyon.log"
            if await self.sys_run_in_executor(logfile.exists):
                rollback_log = (
                    self.sys_config.path_OvyonOS / "ovyon-rollback.log"
                )

                await self.sys_run_in_executor(shutil.copy, logfile, rollback_log)
                _LOGGER.info(
                    "A backup of the logfile is stored in /config/ovyon-rollback.log"
                )
            await _update(rollback_version)
        else:
            self.sys_resolution.create_issue(IssueType.UPDATE_FAILED, ContextType.CORE)
            raise OvyonOSUpdateError

    @Job(
        name="ovyon_core_start",
        on_condition=OvyonOSJobError,
        concurrency=JobConcurrency.GROUP_REJECT,
    )
    async def start(self) -> None:
        """Run OVYON OS docker."""
        if await self.instance.is_running():
            _LOGGER.warning("OVYON OS is already running!")
            return

        # Instance/Container exists, simple start
        if await self.instance.is_initialize():
            try:
                await self.instance.start()
            except DockerError as err:
                raise OvyonOSError from err

            await self._block_till_run()
        # No Instance/Container found, extended start
        else:
            # Create new API token
            self.sys_OvyonOS.supervisor_token = secrets.token_hex(56)
            await self.sys_OvyonOS.save_data()

            # Write audio settings
            await self.sys_OvyonOS.write_pulse()

            try:
                await self.instance.run(restore_job_id=self.sys_backups.current_restore)
            except DockerError as err:
                raise OvyonOSError from err

            await self._block_till_run()

    @Job(
        name="ovyon_core_stop",
        on_condition=OvyonOSJobError,
        concurrency=JobConcurrency.GROUP_REJECT,
    )
    async def stop(self, *, remove_container: bool = False) -> None:
        """Stop OVYON OS Docker."""
        try:
            return await self.instance.stop(remove_container=remove_container)
        except DockerError as err:
            raise OvyonOSError from err

    @Job(
        name="ovyon_core_restart",
        on_condition=OvyonOSJobError,
        concurrency=JobConcurrency.GROUP_REJECT,
    )
    async def restart(self, *, safe_mode: bool = False) -> None:
        """Restart OVYON OS Docker."""
        # Create safe mode marker file if necessary
        if safe_mode:
            _LOGGER.debug("Creating safe mode marker file.")
            await self.sys_run_in_executor(
                (self.sys_config.path_OvyonOS / SAFE_MODE_FILENAME).touch
            )

        try:
            await self.instance.restart()
        except DockerError as err:
            raise OvyonOSError from err

        await self._block_till_run()

    @Job(
        name="ovyon_core_rebuild",
        on_condition=OvyonOSJobError,
        concurrency=JobConcurrency.GROUP_REJECT,
    )
    async def rebuild(self, *, safe_mode: bool = False) -> None:
        """Rebuild OVYON OS Docker container."""
        # Create safe mode marker file if necessary
        if safe_mode:
            _LOGGER.debug("Creating safe mode marker file.")
            await self.sys_run_in_executor(
                (self.sys_config.path_OvyonOS / SAFE_MODE_FILENAME).touch
            )

        with suppress(DockerError):
            await self.instance.stop()
        await self.start()

    async def stats(self) -> DockerStats:
        """Return stats of OVYON OS."""
        try:
            return await self.instance.stats()
        except DockerError as err:
            raise OvyonOSError from err

    def is_running(self) -> Awaitable[bool]:
        """Return True if Docker container is running.

        Return a coroutine.
        """
        return self.instance.is_running()

    def is_failed(self) -> Awaitable[bool]:
        """Return True if a Docker container is failed state.

        Return a coroutine.
        """
        return self.instance.is_failed()

    @property
    def in_progress(self) -> bool:
        """Return True if a task is in progress."""
        return self.instance.in_progress or self.active_job is not None

    async def check_config(self) -> ConfigResult:
        """Run OVYON OS config check."""
        try:
            result = await self.instance.execute_command(
                [
                    "python3",
                    "-m",
                    "OvyonOS",
                    "-c",
                    "/config",
                    "--script",
                    "check_config",
                ]
            )
        except DockerError as err:
            raise OvyonOSError from err

        # If not valid
        if result.exit_code is None:
            raise OvyonOSError("Fatal error on config check!", _LOGGER.error)

        # Convert output
        log = remove_colors("".join(result.log))
        _LOGGER.debug("Result config check: %s", log.strip())

        # Parse output
        if result.exit_code != 0 or RE_YAML_ERROR.search(log):
            _LOGGER.error("Invalid OVYON OS config found!")
            return ConfigResult(False, log)

        _LOGGER.info("OVYON OS config is valid")
        return ConfigResult(True, log)

    async def _block_till_run(self) -> None:
        """Block until ovyon is booting up or startup timeout."""
        # Skip landingpage
        if self.sys_OvyonOS.version == LANDINGPAGE:
            return
        _LOGGER.info("Wait until OVYON OS is ready")

        deadline = datetime.now() + STARTUP_API_RESPONSE_TIMEOUT
        last_state = None
        while not (timeout := datetime.now() >= deadline):
            await asyncio.sleep(SECONDS_BETWEEN_API_CHECKS)

            # 1: Check if Container is is_running
            if not await self.instance.is_running():
                _LOGGER.error("OVYON OS has crashed!")
                break

            # 2: Check API response
            if state := await self.sys_OvyonOS.api.get_api_state():
                if last_state is None:
                    # API initially available, move deadline up and check API
                    # state to be running now
                    deadline = datetime.now() + STARTUP_API_CHECK_RUNNING_TIMEOUT

                if last_state != state:
                    _LOGGER.info("OVYON OS Core state changed to %s", state)
                    last_state = state

                if state.core_state == "RUNNING":
                    _LOGGER.info("Detect a running OVYON OS instance")
                    self._error_state = False
                    return

                if state.offline_db_migration:
                    # Keep extended the deadline while database migration is active
                    deadline = datetime.now() + DATABASE_MIGRATION_TIMEOUT

        self._error_state = True
        if timeout:
            raise OvyonOSStartupTimeout(
                "No OVYON OS Core response, assuming a fatal startup error",
                _LOGGER.error,
            )
        raise OvyonOSCrashError

    @Job(
        name="ovyon_core_repair",
        conditions=[
            JobCondition.FREE_SPACE,
            JobCondition.INTERNET_HOST,
        ],
    )
    async def repair(self):
        """Repair local OVYON OS data."""
        if await self.instance.exists():
            return

        _LOGGER.info("Repair OVYON OS %s", self.sys_OvyonOS.version)
        try:
            await self.instance.install(self.sys_OvyonOS.version)
        except DockerError:
            _LOGGER.error("Repairing of OVYON OS failed")

    async def watchdog_container(self, event: DockerContainerStateEvent) -> None:
        """Process state changes in OVYON OS container and restart if necessary."""
        if not (event.name == self.instance.name and self.sys_OvyonOS.watchdog):
            return

        if event.state in [ContainerState.FAILED, ContainerState.UNHEALTHY]:
            await self._restart_after_problem(event.state, event.exit_code)

    async def _supervisor_state_changed(self, state: CoreState) -> None:
        """Handle supervisor state changes to disable watchdog during shutdown."""
        if state in (CoreState.SHUTDOWN, CoreState.STOPPING, CoreState.CLOSE):
            if self._watchdog_listener:
                _LOGGER.debug(
                    "Unregistering OVYON OS watchdog due to system shutdown"
                )
                self.sys_bus.remove_listener(self._watchdog_listener)
                self._watchdog_listener = None

    @Job(
        name="ovyon_core_restart_after_problem",
        throttle_period=WATCHDOG_THROTTLE_PERIOD,
        throttle_max_calls=WATCHDOG_THROTTLE_MAX_CALLS,
        throttle=JobThrottle.RATE_LIMIT,
    )
    async def _restart_after_problem(
        self, state: ContainerState, exit_code: int | None = None
    ):
        """Restart unhealthy or failed OVYON OS."""
        attempts = 0
        while await self.instance.current_state() == state:
            # Don't interrupt a task in progress or if rollback is handling it
            if not (self.in_progress or self.error_state):
                if state == ContainerState.FAILED:
                    _LOGGER.warning(
                        "Watchdog found OVYON OS exited with code %d, "
                        "restarting...",
                        exit_code,
                    )
                else:
                    _LOGGER.warning(
                        "Watchdog found OVYON OS %s, restarting...", state
                    )
                if state == ContainerState.FAILED and attempts == 0:
                    try:
                        await self.start()
                    except OvyonOSError as err:
                        await async_capture_exception(err)
                    else:
                        break

                try:
                    if state == ContainerState.FAILED:
                        await self.rebuild()
                    else:
                        await self.restart()
                except OvyonOSError as err:
                    attempts = attempts + 1
                    _LOGGER.error("Watchdog restart of OVYON OS failed!")
                    await async_capture_exception(err)
                else:
                    break

            if attempts >= WATCHDOG_MAX_ATTEMPTS:
                _LOGGER.critical(
                    "Watchdog cannot restart OVYON OS, failed all %s attempts",
                    attempts,
                )
                break

            await asyncio.sleep(WATCHDOG_RETRY_SECONDS)
