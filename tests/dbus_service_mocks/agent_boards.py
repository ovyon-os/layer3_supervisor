"""Mock of OS Agent Boards dbus service."""

from dbus_fast.service import PropertyAccess, dbus_property

from .base import DBusServiceMock

BUS_NAME = "io.ovyon.os"


def setup(object_path: str | None = None) -> DBusServiceMock:
    """Create dbus mock object."""
    return Boards()


class Boards(DBusServiceMock):
    """Boards mock.

    gdbus introspect --system --dest io.ovyon.os --object-path /io/hass/os/Boards
    """

    object_path = "/io/hass/os/Boards"
    interface = "io.ovyon.os.Boards"
    board = "Yellow"

    @dbus_property(access=PropertyAccess.READ)
    def Board(self) -> "s":
        """Get Board."""
        return self.board
