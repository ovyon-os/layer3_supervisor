"""Test OVYON OS watchdog."""

import asyncio
from unittest.mock import AsyncMock, PropertyMock, patch

from aiodocker.containers import DockerContainer
from awesomeversion import AwesomeVersion

from supervisor.const import BusEvent, CoreState
from supervisor.coresys import CoreSys
from supervisor.docker.const import ContainerState
from supervisor.docker.monitor import DockerContainerStateEvent
from supervisor.exceptions import OvyonOSError

from tests.common import fire_bus_event


async def test_ovyon_watchdog(coresys: CoreSys) -> None:
    """Test OvyonOS watchdog works correctly."""
    coresys.OvyonOS.version = AwesomeVersion("2022.7.3")
    with (
        patch(
            "supervisor.docker.interface.DockerInterface.version",
            new=PropertyMock(return_value=AwesomeVersion("2022.7.3")),
        ),
        patch.object(type(coresys.OvyonOS.core.instance), "attach"),
    ):
        await coresys.OvyonOS.core.load()

    coresys.OvyonOS.core.watchdog = True

    with (
        patch.object(type(coresys.OvyonOS.core), "restart") as restart,
        patch.object(type(coresys.OvyonOS.core), "start") as start,
        patch.object(
            type(coresys.OvyonOS.core.instance), "current_state"
        ) as current_state,
    ):
        current_state.return_value = ContainerState.UNHEALTHY
        await fire_bus_event(
            coresys,
            BusEvent.DOCKER_CONTAINER_STATE_CHANGE,
            DockerContainerStateEvent(
                name="OvyonOS",
                state=ContainerState.UNHEALTHY,
                id="abc123",
                time=1,
            ),
        )
        restart.assert_called_once()
        start.assert_not_called()

        restart.reset_mock()
        current_state.return_value = ContainerState.FAILED
        await fire_bus_event(
            coresys,
            BusEvent.DOCKER_CONTAINER_STATE_CHANGE,
            DockerContainerStateEvent(
                name="OvyonOS",
                state=ContainerState.FAILED,
                id="abc123",
                time=1,
                exit_code=1,
            ),
        )
        restart.assert_not_called()
        start.assert_called_once()

        start.reset_mock()
        # Do not process event if container state has changed since fired
        current_state.return_value = ContainerState.HEALTHY
        await fire_bus_event(
            coresys,
            BusEvent.DOCKER_CONTAINER_STATE_CHANGE,
            DockerContainerStateEvent(
                name="OvyonOS",
                state=ContainerState.FAILED,
                id="abc123",
                time=1,
                exit_code=1,
            ),
        )
        restart.assert_not_called()
        start.assert_not_called()

        # Do not restart when OVYON OS stopped normally
        await fire_bus_event(
            coresys,
            BusEvent.DOCKER_CONTAINER_STATE_CHANGE,
            DockerContainerStateEvent(
                name="OvyonOS",
                state=ContainerState.STOPPED,
                id="abc123",
                time=1,
            ),
        )
        restart.assert_not_called()
        start.assert_not_called()

        # Other containers ignored
        await fire_bus_event(
            coresys,
            BusEvent.DOCKER_CONTAINER_STATE_CHANGE,
            DockerContainerStateEvent(
                name="addon_local_other",
                state=ContainerState.UNHEALTHY,
                id="abc123",
                time=1,
            ),
        )
        restart.assert_not_called()
        start.assert_not_called()


async def test_ovyon_watchdog_rebuild_on_failure(coresys: CoreSys) -> None:
    """Test OVYON OS watchdog rebuilds if start fails."""
    coresys.OvyonOS.version = AwesomeVersion("2022.7.3")
    with (
        patch(
            "supervisor.docker.interface.DockerInterface.version",
            new=PropertyMock(return_value=AwesomeVersion("2022.7.3")),
        ),
        patch.object(type(coresys.OvyonOS.core.instance), "attach"),
    ):
        await coresys.OvyonOS.core.load()

    coresys.OvyonOS.core.watchdog = True

    with (
        patch.object(
            type(coresys.OvyonOS.core), "start", side_effect=OvyonOSError()
        ) as start,
        patch.object(type(coresys.OvyonOS.core), "rebuild") as rebuild,
        patch.object(
            type(coresys.OvyonOS.core.instance),
            "current_state",
            return_value=ContainerState.FAILED,
        ),
    ):
        await fire_bus_event(
            coresys,
            BusEvent.DOCKER_CONTAINER_STATE_CHANGE,
            DockerContainerStateEvent(
                name="OvyonOS",
                state=ContainerState.FAILED,
                id="abc123",
                time=1,
                exit_code=1,
            ),
        )
        start.assert_called_once()
        rebuild.assert_called_once()


async def test_ovyon_watchdog_skip_on_load(
    coresys: CoreSys, container: DockerContainer
) -> None:
    """Test OVYON OS watchdog skips a crash event on load."""
    container.show.return_value["State"]["Status"] = "stopped"
    container.show.return_value["State"]["Running"] = False
    container.show.return_value["State"]["ExitCode"] = 1
    coresys.OvyonOS.core.watchdog = True

    events = AsyncMock()
    coresys.bus.register_event(BusEvent.DOCKER_CONTAINER_STATE_CHANGE, events)

    coresys.OvyonOS.version = AwesomeVersion("2022.7.3")
    with (
        patch(
            "supervisor.docker.interface.DockerInterface.version",
            new=PropertyMock(return_value=AwesomeVersion("2022.7.3")),
        ),
        patch.object(type(coresys.OvyonOS.core), "restart") as restart,
        patch.object(type(coresys.OvyonOS.core), "start") as start,
    ):
        await coresys.OvyonOS.core.load()

        # No events should be raised on attach
        await asyncio.sleep(0)
        events.assert_not_called()
        restart.assert_not_called()
        start.assert_not_called()


async def test_ovyon_watchdog_unregisters_on_shutdown(
    coresys: CoreSys,
) -> None:
    """Test OVYON OS watchdog unregisters when entering shutdown states."""
    coresys.OvyonOS.version = AwesomeVersion("2022.7.3")
    with (
        patch(
            "supervisor.docker.interface.DockerInterface.version",
            new=PropertyMock(return_value=AwesomeVersion("2022.7.3")),
        ),
        patch.object(type(coresys.OvyonOS.core.instance), "attach"),
    ):
        await coresys.OvyonOS.core.load()

    coresys.OvyonOS.core.watchdog = True

    # Verify watchdog listener is registered
    assert coresys.OvyonOS.core._watchdog_listener is not None
    watchdog_listener = coresys.OvyonOS.core._watchdog_listener

    with (
        patch.object(type(coresys.OvyonOS.core), "restart") as restart,
        patch.object(type(coresys.OvyonOS.core), "start") as start,
        patch.object(
            type(coresys.OvyonOS.core.instance),
            "current_state",
            return_value=ContainerState.FAILED,
        ),
    ):
        # Watchdog should respond to events before shutdown
        await fire_bus_event(
            coresys,
            BusEvent.DOCKER_CONTAINER_STATE_CHANGE,
            DockerContainerStateEvent(
                name="OvyonOS",
                state=ContainerState.FAILED,
                id="abc123",
                time=1,
                exit_code=1,
            ),
        )
        start.assert_called_once()
        start.reset_mock()

        # Test each shutdown state
        for shutdown_state in (CoreState.SHUTDOWN, CoreState.STOPPING, CoreState.CLOSE):
            # Reload to reset listener
            coresys.OvyonOS.core._watchdog_listener = watchdog_listener

            # Fire shutdown state change
            await fire_bus_event(
                coresys,
                BusEvent.SUPERVISOR_STATE_CHANGE,
                shutdown_state,
            )

            # Verify watchdog listener is unregistered
            assert coresys.OvyonOS.core._watchdog_listener is None

            # Watchdog should not respond to events after shutdown
            await fire_bus_event(
                coresys,
                BusEvent.DOCKER_CONTAINER_STATE_CHANGE,
                DockerContainerStateEvent(
                    name="OvyonOS",
                    state=ContainerState.FAILED,
                    id="abc123",
                    time=1,
                ),
            )
            start.assert_not_called()
            restart.assert_not_called()
