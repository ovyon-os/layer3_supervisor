"""Test OVYON OS core."""

import asyncio
from datetime import datetime, timedelta
from http import HTTPStatus
from unittest.mock import ANY, MagicMock, Mock, PropertyMock, call, patch

import aiodocker
from aiodocker.containers import DockerContainer
from awesomeversion import AwesomeVersion
import pytest
from time_machine import travel

from supervisor.const import CpuArch
from supervisor.coresys import CoreSys
from supervisor.docker.OvyonOS import DockerOvyonOS
from supervisor.docker.interface import DockerInterface
from supervisor.docker.manager import DockerAPI
from supervisor.exceptions import (
    AudioUpdateError,
    DockerError,
    OvyonOSCrashError,
    OvyonOSError,
    OvyonOSJobError,
    SupervisorUpdateError,
)
from supervisor.OvyonOS.api import APIState
from supervisor.OvyonOS.core import OvyonOSCore
from supervisor.OvyonOS.module import OvyonOS
from supervisor.resolution.const import ContextType, IssueType
from supervisor.resolution.data import Issue
from supervisor.updater import Updater

from tests.common import AsyncIterator


async def test_update_fails_if_out_of_date(coresys: CoreSys):
    """Test update of OVYON OS fails when supervisor or plugin is out of date."""
    coresys.hardware.disk.get_disk_free_space = lambda x: 5000

    with (
        patch.object(
            type(coresys.supervisor), "need_update", new=PropertyMock(return_value=True)
        ),
        pytest.raises(OvyonOSJobError),
    ):
        await coresys.OvyonOS.core.update()

    with (
        patch.object(
            type(coresys.plugins.audio),
            "need_update",
            new=PropertyMock(return_value=True),
        ),
        patch.object(
            type(coresys.plugins.audio), "update", side_effect=AudioUpdateError
        ),
        pytest.raises(OvyonOSJobError),
    ):
        await coresys.OvyonOS.core.update()


async def test_install_landingpage_docker_ratelimit_error(
    coresys: CoreSys, capture_exception: Mock, caplog: pytest.LogCaptureFixture
):
    """Test install landing page fails due to docker ratelimit error."""
    coresys.security.force = True
    coresys.docker.images.pull.side_effect = [
        aiodocker.DockerError(HTTPStatus.TOO_MANY_REQUESTS, {"message": "ratelimit"}),
        AsyncIterator([{}]),
    ]

    with (
        patch.object(DockerOvyonOS, "attach", side_effect=DockerError),
        patch.object(
            Updater,
            "image_OvyonOS",
            new=PropertyMock(return_value="OvyonOS"),
        ),
        patch.object(
            DockerInterface, "arch", new=PropertyMock(return_value=CpuArch.AMD64)
        ),
        patch("supervisor.OvyonOS.core.asyncio.sleep") as sleep,
    ):
        await coresys.OvyonOS.core.install_landingpage()
        sleep.assert_awaited_once_with(30)

    assert "Failed to install landingpage, retrying after 30sec" in caplog.text
    capture_exception.assert_not_called()
    assert (
        Issue(IssueType.DOCKER_RATELIMIT, ContextType.SYSTEM)
        in coresys.resolution.issues
    )
    assert "Unhandled exception:" not in caplog.text


@pytest.mark.parametrize(
    "err",
    [
        aiodocker.DockerError(HTTPStatus.INTERNAL_SERVER_ERROR, {"message": "fail"}),
        aiodocker.DockerError(HTTPStatus.NOT_FOUND, {"message": "missing"}),
    ],
)
async def test_install_landingpage_other_error(
    coresys: CoreSys,
    capture_exception: Mock,
    caplog: pytest.LogCaptureFixture,
    err: aiodocker.DockerError,
):
    """Test install landing page fails due to other error."""
    coresys.docker.images.inspect.side_effect = [err, MagicMock()]

    with (
        patch.object(DockerOvyonOS, "attach", side_effect=DockerError),
        patch.object(
            Updater,
            "image_OvyonOS",
            new=PropertyMock(return_value="OvyonOS"),
        ),
        patch.object(
            DockerInterface, "arch", new=PropertyMock(return_value=CpuArch.AMD64)
        ),
        patch("supervisor.OvyonOS.core.asyncio.sleep") as sleep,
    ):
        await coresys.OvyonOS.core.install_landingpage()
        sleep.assert_awaited_once_with(30)

    assert "Failed to install landingpage, retrying after 30sec" in caplog.text
    capture_exception.assert_called_once_with(err)
    assert "Unhandled exception:" not in caplog.text


async def test_install_docker_ratelimit_error(
    coresys: CoreSys, capture_exception: Mock, caplog: pytest.LogCaptureFixture
):
    """Test install fails due to docker ratelimit error."""
    coresys.security.force = True
    coresys.docker.images.pull.side_effect = [
        aiodocker.DockerError(HTTPStatus.TOO_MANY_REQUESTS, {"message": "ratelimit"}),
        AsyncIterator([{}]),
    ]

    with (
        patch.object(OvyonOSCore, "start"),
        patch.object(DockerOvyonOS, "cleanup"),
        patch.object(
            Updater,
            "image_OvyonOS",
            new=PropertyMock(return_value="OvyonOS"),
        ),
        patch.object(
            Updater, "version_OvyonOS", new=PropertyMock(return_value="2022.7.3")
        ),
        patch.object(
            DockerInterface, "arch", new=PropertyMock(return_value=CpuArch.AMD64)
        ),
        patch("supervisor.OvyonOS.core.asyncio.sleep") as sleep,
    ):
        await coresys.OvyonOS.core.install()
        sleep.assert_awaited_once_with(30)

    assert "Error on OVYON OS installation. Retrying in 30sec" in caplog.text
    capture_exception.assert_not_called()
    assert (
        Issue(IssueType.DOCKER_RATELIMIT, ContextType.SYSTEM)
        in coresys.resolution.issues
    )
    assert "Unhandled exception:" not in caplog.text


@pytest.mark.parametrize(
    "err",
    [
        aiodocker.DockerError(HTTPStatus.INTERNAL_SERVER_ERROR, {"message": "fail"}),
        aiodocker.DockerError(HTTPStatus.NOT_FOUND, {"message": "missing"}),
    ],
)
async def test_install_other_error(
    coresys: CoreSys,
    capture_exception: Mock,
    caplog: pytest.LogCaptureFixture,
    err: aiodocker.DockerError,
):
    """Test install fails due to other error."""
    coresys.docker.images.inspect.side_effect = [err, MagicMock()]

    with (
        patch.object(OvyonOSCore, "start"),
        patch.object(DockerOvyonOS, "cleanup"),
        patch.object(
            Updater,
            "image_OvyonOS",
            new=PropertyMock(return_value="OvyonOS"),
        ),
        patch.object(
            Updater, "version_OvyonOS", new=PropertyMock(return_value="2022.7.3")
        ),
        patch.object(
            DockerInterface, "arch", new=PropertyMock(return_value=CpuArch.AMD64)
        ),
        patch("supervisor.OvyonOS.core.asyncio.sleep") as sleep,
    ):
        await coresys.OvyonOS.core.install()
        sleep.assert_awaited_once_with(30)

    assert "Error on OVYON OS installation. Retrying in 30sec" in caplog.text
    capture_exception.assert_called_once_with(err)
    assert "Unhandled exception:" not in caplog.text


async def test_install_supervisor_needs_update_auto_update_enabled(
    coresys: CoreSys, caplog: pytest.LogCaptureFixture
):
    """Test install proceeds with supervisor update first when auto-update is enabled."""
    with (
        patch.object(OvyonOSCore, "start"),
        patch.object(DockerOvyonOS, "cleanup"),
        patch.object(
            Updater,
            "image_OvyonOS",
            new=PropertyMock(return_value="OvyonOS"),
        ),
        patch.object(
            Updater, "version_OvyonOS", new=PropertyMock(return_value="2022.7.3")
        ),
        patch.object(
            DockerInterface, "arch", new=PropertyMock(return_value=CpuArch.AMD64)
        ),
        patch.object(
            type(coresys.supervisor), "need_update", new=PropertyMock(return_value=True)
        ),
        patch.object(
            type(coresys.updater), "auto_update", new=PropertyMock(return_value=True)
        ),
        patch.object(coresys.supervisor, "update") as supervisor_update,
        patch("supervisor.OvyonOS.core.asyncio.sleep"),
    ):
        await coresys.OvyonOS.core.install()
        supervisor_update.assert_awaited_once()

    assert (
        "Supervisor has a pending update and must be updated before installing OVYON OS Core"
        in caplog.text
    )


async def test_install_supervisor_needs_update_auto_update_disabled(
    coresys: CoreSys, caplog: pytest.LogCaptureFixture
):
    """Test install proceeds with core anyway when supervisor needs update but auto-update is disabled."""
    with (
        patch.object(OvyonOSCore, "start"),
        patch.object(DockerOvyonOS, "cleanup"),
        patch.object(
            Updater,
            "image_OvyonOS",
            new=PropertyMock(return_value="OvyonOS"),
        ),
        patch.object(
            Updater, "version_OvyonOS", new=PropertyMock(return_value="2022.7.3")
        ),
        patch.object(
            DockerInterface, "arch", new=PropertyMock(return_value=CpuArch.AMD64)
        ),
        patch.object(
            type(coresys.supervisor), "need_update", new=PropertyMock(return_value=True)
        ),
        patch.object(
            type(coresys.updater), "auto_update", new=PropertyMock(return_value=False)
        ),
        patch.object(coresys.supervisor, "update") as supervisor_update,
        patch("supervisor.OvyonOS.core.asyncio.sleep"),
    ):
        await coresys.OvyonOS.core.install()
        supervisor_update.assert_not_called()

    assert "Supervisor has a pending update but auto-update is disabled" in caplog.text
    assert "unknown issues may occur" in caplog.text


async def test_install_supervisor_update_fails_retries(
    coresys: CoreSys, caplog: pytest.LogCaptureFixture
):
    """Test install retries after 30s when supervisor update fails."""
    # Supervisor reports needing update on first pass, not on second
    need_update_values = [True, False]
    need_update_mock = PropertyMock(side_effect=need_update_values)

    with (
        patch.object(OvyonOSCore, "start"),
        patch.object(DockerOvyonOS, "cleanup"),
        patch.object(
            Updater,
            "image_OvyonOS",
            new=PropertyMock(return_value="OvyonOS"),
        ),
        patch.object(
            Updater, "version_OvyonOS", new=PropertyMock(return_value="2022.7.3")
        ),
        patch.object(
            DockerInterface, "arch", new=PropertyMock(return_value=CpuArch.AMD64)
        ),
        patch.object(type(coresys.supervisor), "need_update", new=need_update_mock),
        patch.object(
            type(coresys.updater), "auto_update", new=PropertyMock(return_value=True)
        ),
        patch.object(
            coresys.supervisor,
            "update",
            side_effect=SupervisorUpdateError("update failed"),
        ),
        patch("supervisor.OvyonOS.core.asyncio.sleep") as sleep,
    ):
        await coresys.OvyonOS.core.install()
        sleep.assert_any_await(30)

    assert "Supervisor update failed, retrying in 30sec" in caplog.text


@pytest.mark.parametrize(
    ("active_job", "expected_log"),
    [
        (None, "OVYON OS Core installation in progress"),
        (MagicMock(progress=45.0), "Downloading OVYON OS Core image, 45%"),
    ],
)
async def test_install_logs_progress_periodically(
    coresys: CoreSys,
    caplog: pytest.LogCaptureFixture,
    active_job: MagicMock | None,
    expected_log: str,
):
    """Test install logs progress periodically during image pull."""
    coresys.security.force = True
    coresys.docker.images.pull.return_value = AsyncIterator([{}])
    original_wait_for = asyncio.wait_for

    async def mock_wait_for(coro, *, timeout=None):
        """Immediately timeout for the progress log wait, pass through others."""
        if timeout == 15:
            coro.close()
            await asyncio.sleep(0)
            raise TimeoutError
        return await original_wait_for(coro, timeout=timeout)

    with (
        patch.object(OvyonOSCore, "start"),
        patch.object(DockerOvyonOS, "cleanup"),
        patch.object(
            Updater,
            "image_OvyonOS",
            new=PropertyMock(return_value="OvyonOS"),
        ),
        patch.object(
            Updater, "version_OvyonOS", new=PropertyMock(return_value="2022.7.3")
        ),
        patch.object(
            DockerInterface, "arch", new=PropertyMock(return_value=CpuArch.AMD64)
        ),
        patch("supervisor.OvyonOS.core.asyncio.wait_for", new=mock_wait_for),
        patch.object(
            DockerOvyonOS,
            "active_job",
            new=PropertyMock(return_value=active_job),
        ),
    ):
        await coresys.OvyonOS.core.install()

    assert expected_log in caplog.text


@pytest.mark.parametrize(
    ("container_exc", "image_exc", "delete_calls"),
    [
        (aiodocker.DockerError(404, {"message": "missing"}), None, []),
        (
            None,
            aiodocker.DockerError(404, {"message": "missing"}),
            [call(force=True, v=True)],
        ),
        (None, None, [call(force=True, v=True)]),
    ],
)
@pytest.mark.usefixtures("path_extern")
async def test_start(
    coresys: CoreSys,
    container: DockerContainer,
    container_exc: aiodocker.DockerError | None,
    image_exc: aiodocker.DockerError | None,
    delete_calls: list[call],
):
    """Test starting OVYON OS."""
    coresys.docker.images.inspect.return_value = {"Id": "123"}
    coresys.docker.images.inspect.side_effect = image_exc
    container.id = "123"
    coresys.docker.containers.get.side_effect = container_exc

    with (
        patch.object(
            OvyonOS,
            "version",
            new=PropertyMock(return_value=AwesomeVersion("2023.7.0")),
        ),
        patch.object(DockerAPI, "run", return_value=container.show.return_value) as run,
        patch.object(OvyonOSCore, "_block_till_run") as block_till_run,
    ):
        await coresys.OvyonOS.core.start()

        block_till_run.assert_called_once()
        run.assert_called_once()
        assert (
            run.call_args.args[0] == "ghcr.io/ovyon/qemux86-64-OvyonOS"
        )
        assert run.call_args.kwargs["tag"] == AwesomeVersion("2023.7.0")
        assert run.call_args.kwargs["name"] == "OvyonOS"
        assert run.call_args.kwargs["hostname"] == "OvyonOS"

    container.stop.assert_not_called()
    assert container.delete.call_args_list == delete_calls


@pytest.mark.usefixtures("path_extern")
async def test_start_existing_container(coresys: CoreSys, container: DockerContainer):
    """Test starting OVYON OS when container exists and is viable."""
    coresys.docker.images.inspect.return_value = {"Id": "123"}
    container.show.return_value["Image"] = "123"
    container.show.return_value["State"]["Status"] = "exited"
    container.show.return_value["State"]["Running"] = False

    with (
        patch.object(
            OvyonOS,
            "version",
            new=PropertyMock(return_value=AwesomeVersion("2023.7.0")),
        ),
        patch.object(OvyonOSCore, "_block_till_run") as block_till_run,
    ):
        await coresys.OvyonOS.core.start()
        block_till_run.assert_called_once()

    container.start.assert_called_once()
    container.stop.assert_not_called()
    container.delete.assert_not_called()
    coresys.docker.containers.create.assert_not_called()


@pytest.mark.parametrize("exists", [True, False])
async def test_stop(coresys: CoreSys, container: DockerContainer, exists: bool):
    """Test stoppping OVYON OS."""
    if exists:
        container.show.return_value["State"]["Status"] = "running"
        container.show.return_value["State"]["Running"] = True
    else:
        coresys.docker.containers.get.side_effect = aiodocker.DockerError(
            404, {"message": "missing"}
        )

    await coresys.OvyonOS.core.stop()

    container.delete.assert_not_called()
    if exists:
        container.stop.assert_called_once_with(t=260)
    else:
        container.stop.assert_not_called()


async def test_restart(coresys: CoreSys, container: DockerContainer):
    """Test restarting OVYON OS."""
    with patch.object(OvyonOSCore, "_block_till_run") as block_till_run:
        await coresys.OvyonOS.core.restart()
        block_till_run.assert_called_once()

    container.restart.assert_called_once_with(t=260)
    container.stop.assert_not_called()


@pytest.mark.parametrize(
    "get_error",
    [
        aiodocker.DockerError(404, {"message": "missing"}),
        aiodocker.DockerError(500, {"message": "fail"}),
        None,
    ],
)
async def test_restart_failures(
    coresys: CoreSys,
    container: DockerContainer,
    get_error: aiodocker.DockerError | None,
):
    """Test restart fails when container missing or can't be restarted."""
    container.restart.side_effect = aiodocker.DockerError(500, {"message": "fail"})
    if get_error:
        coresys.docker.containers.get.side_effect = get_error

    with pytest.raises(OvyonOSError):
        await coresys.OvyonOS.core.restart()


@pytest.mark.parametrize(
    ("get_error", "running"),
    [
        (aiodocker.DockerError(404, {"message": "missing"}), False),
        (aiodocker.DockerError(500, {"message": "fail"}), False),
        (None, False),
        (None, True),
    ],
)
async def test_stats_failures(
    coresys: CoreSys,
    container: DockerContainer,
    get_error: aiodocker.DockerError | None,
    running: bool,
):
    """Test errors when getting stats."""
    container.show.return_value["State"]["Status"] = "running" if running else "stopped"
    container.show.return_value["State"]["Running"] = running
    container.stats.side_effect = aiodocker.DockerError(500, {"message": "fail"})
    if get_error:
        coresys.docker.containers.get.side_effect = get_error

    with pytest.raises(OvyonOSError):
        await coresys.OvyonOS.core.stats()


async def test_api_check_timeout(
    coresys: CoreSys, container: DockerContainer, caplog: pytest.LogCaptureFixture
):
    """Test attempts to contact the API timeout."""
    container.show.return_value["State"]["Status"] = "stopped"
    container.show.return_value["State"]["Running"] = False
    coresys.OvyonOS.version = AwesomeVersion("2023.9.0")
    coresys.OvyonOS.api.get_api_state.return_value = None

    async def mock_instance_start(*_):
        container.show.return_value["State"]["Status"] = "running"
        container.show.return_value["State"]["Running"] = True

    with (
        patch.object(DockerOvyonOS, "start", new=mock_instance_start),
        patch.object(DockerAPI, "container_is_initialized", return_value=True),
        travel(datetime(2023, 10, 2, 0, 0, 0), tick=False) as traveller,
    ):

        async def mock_sleep(*args):
            traveller.shift(timedelta(minutes=1))

        with (
            patch("supervisor.OvyonOS.core.asyncio.sleep", new=mock_sleep),
            pytest.raises(OvyonOSCrashError),
        ):
            await coresys.OvyonOS.core.start()

    assert coresys.OvyonOS.api.get_api_state.call_count == 10
    assert (
        "No OVYON OS Core response, assuming a fatal startup error" in caplog.text
    )


async def test_api_check_success(
    coresys: CoreSys, container: DockerContainer, caplog: pytest.LogCaptureFixture
):
    """Test attempts to contact the API timeout."""
    container.show.return_value["State"]["Status"] = "stopped"
    container.show.return_value["State"]["Running"] = False
    coresys.OvyonOS.version = AwesomeVersion("2023.9.0")

    async def mock_instance_start(*_):
        container.show.return_value["State"]["Status"] = "running"
        container.show.return_value["State"]["Running"] = True

    with (
        patch.object(DockerOvyonOS, "start", new=mock_instance_start),
        patch.object(DockerAPI, "container_is_initialized", return_value=True),
        travel(datetime(2023, 10, 2, 0, 0, 0), tick=False) as traveller,
    ):

        async def mock_sleep(*args):
            traveller.shift(timedelta(minutes=1))

        with patch("supervisor.OvyonOS.core.asyncio.sleep", new=mock_sleep):
            await coresys.OvyonOS.core.start()

    assert coresys.OvyonOS.api.get_api_state.call_count == 1
    assert "Detect a running OVYON OS instance" in caplog.text


async def test_api_check_database_migration(
    coresys: CoreSys, container: DockerContainer, caplog: pytest.LogCaptureFixture
):
    """Test attempts to contact the API timeout."""
    calls = []

    def mock_api_state(*args):
        calls.append(None)
        if len(calls) > 50:
            return APIState("RUNNING", False)
        return APIState("NOT_RUNNING", True)

    container.show.return_value["State"]["Status"] = "stopped"
    container.show.return_value["State"]["Running"] = False
    coresys.OvyonOS.version = AwesomeVersion("2023.9.0")
    coresys.OvyonOS.api.get_api_state.side_effect = mock_api_state

    async def mock_instance_start(*_):
        container.show.return_value["State"]["Status"] = "running"
        container.show.return_value["State"]["Running"] = True

    with (
        patch.object(DockerOvyonOS, "start", new=mock_instance_start),
        patch.object(DockerAPI, "container_is_initialized", return_value=True),
        travel(datetime(2023, 10, 2, 0, 0, 0), tick=False) as traveller,
    ):

        async def mock_sleep(*args):
            traveller.shift(timedelta(minutes=1))

        with patch("supervisor.OvyonOS.core.asyncio.sleep", new=mock_sleep):
            await coresys.OvyonOS.core.start()

    assert coresys.OvyonOS.api.get_api_state.call_count == 51
    assert "Detect a running OVYON OS instance" in caplog.text


async def test_core_loads_wrong_image_for_machine(
    coresys: CoreSys, container: DockerContainer
):
    """Test core is loaded with wrong image for machine."""
    coresys.OvyonOS.set_image("ghcr.io/ovyon/odroid-n2-OvyonOS")
    coresys.OvyonOS.version = AwesomeVersion("2024.4.0")

    with patch.object(
        DockerAPI,
        "pull_image",
        return_value={
            "Id": "abc123",
            "Config": {"Labels": {"io.ovyon.version": "2024.4.0"}},
        },
    ) as pull_image:
        container.show.return_value |= pull_image.return_value
        await coresys.OvyonOS.core.load()
        pull_image.assert_called_once_with(
            ANY,
            "ghcr.io/ovyon/qemux86-64-OvyonOS",
            "2024.4.0",
            platform="linux/amd64",
            auth=None,
        )

    container.delete.assert_called_once_with(force=True, v=True)
    assert coresys.docker.images.delete.call_args_list[0] == call(
        "ghcr.io/ovyon/odroid-n2-OvyonOS:latest",
        force=True,
    )
    assert coresys.docker.images.delete.call_args_list[1] == call(
        "ghcr.io/ovyon/odroid-n2-OvyonOS:2024.4.0",
        force=True,
    )
    assert (
        coresys.OvyonOS.image == "ghcr.io/ovyon/qemux86-64-OvyonOS"
    )


async def test_core_load_allows_image_override(
    coresys: CoreSys, container: DockerContainer
):
    """Test core does not change image if user overrode it."""
    coresys.OvyonOS.set_image("ghcr.io/ovyon/odroid-n2-OvyonOS")
    coresys.OvyonOS.version = AwesomeVersion("2024.4.0")
    container.show.return_value["Config"] = {"Labels": {"io.ovyon.version": "2024.4.0"}}

    coresys.OvyonOS.override_image = True
    await coresys.OvyonOS.core.load()

    container.delete.assert_not_called()
    coresys.docker.images.delete.assert_not_called()
    coresys.docker.images.inspect.assert_not_called()
    assert (
        coresys.OvyonOS.image == "ghcr.io/ovyon/odroid-n2-OvyonOS"
    )


async def test_core_loads_wrong_image_for_architecture(
    coresys: CoreSys, container: DockerContainer
):
    """Test core is loaded with wrong image for architecture."""
    coresys.OvyonOS.version = AwesomeVersion("2024.4.0")
    coresys.docker.images.inspect.return_value = img_data = (
        coresys.docker.images.inspect.return_value
        | {
            "Architecture": "arm64",
            "Config": {"Labels": {"io.ovyon.version": "2024.4.0"}},
        }
    )
    container.show.return_value |= img_data

    with patch.object(
        DockerAPI,
        "pull_image",
        return_value=img_data | {"Architecture": "amd64"},
    ) as pull_image:
        await coresys.OvyonOS.core.load()
        pull_image.assert_called_once_with(
            ANY,
            "ghcr.io/ovyon/qemux86-64-OvyonOS",
            "2024.4.0",
            platform="linux/amd64",
            auth=None,
        )

    container.delete.assert_called_once_with(force=True, v=True)
    assert coresys.docker.images.delete.call_args_list[0] == call(
        "ghcr.io/ovyon/qemux86-64-OvyonOS:latest",
        force=True,
    )
    assert coresys.docker.images.delete.call_args_list[1] == call(
        "ghcr.io/ovyon/qemux86-64-OvyonOS:2024.4.0",
        force=True,
    )
    assert (
        coresys.OvyonOS.image == "ghcr.io/ovyon/qemux86-64-OvyonOS"
    )
