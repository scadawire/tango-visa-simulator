# Simulates a SCPI instrument reachable over a raw tcp socket, the transport
# behind the VISA resource TCPIP0::<host>::<port>::SOCKET.
#
# Serving scpi over tcp rather than emulating a VISA layer keeps the simulator
# honest: the driver connects through real pyvisa with its real socket backend,
# and only the instrument at the far end is simulated. Gpib, usb and serial
# instruments speak the same scpi on top of a different transport, so a driver
# verified here differs only in its resource string.

import time
import os
import json
import random
import socketserver
import threading
from collections import deque
from json import JSONDecodeError
from tango import AttrQuality, AttrWriteType, DevState, Attr, CmdArgType, UserDefaultAttrProp
from tango.server import Device, attribute, command, DeviceMeta
from tango.server import class_property, device_property, run


DEFAULT_VALUES = {
    "MEAS:VOLT:DC": 1.234,
    "MEAS:CURR:DC": 0.056,
    "SOUR:VOLT": 0.0,
    "SOUR:FREQ": 1000.0,
    "OUTP:STAT": 0,
    "SYST:NAME": "simulator",
    "TRAC:DATA": [1.0, 2.0, 3.0, 4.0, 5.0],
}


class ScpiEngine:
    """The instrument itself: holds the values and answers scpi commands."""

    def __init__(self, identity, values=None, noise=0.0):
        self.identity = identity
        self.defaults = dict(DEFAULT_VALUES if values is None else values)
        self.values = dict(self.defaults)
        self.errors = deque()
        self.noise = noise
        self.lock = threading.Lock()

    # scpi is case insensitive and tolerates a leading colon
    def normalize(self, node):
        return node.strip().lstrip(":").upper()

    def format_value(self, value):
        if isinstance(value, bool):
            return "1" if value else "0"
        if isinstance(value, float):
            return "%g" % value
        if isinstance(value, (list, tuple)):
            return ",".join(self.format_value(v) for v in value)
        return str(value)

    # a written value adopts the type of the value it replaces, like a real
    # instrument rejecting a string for a numeric setting
    def parse_value(self, text, previous):
        if isinstance(previous, bool):
            return text.strip().upper() in ("1", "ON", "TRUE")
        if isinstance(previous, float):
            return float(text)
        if isinstance(previous, int):
            return int(float(text))
        if isinstance(previous, (list, tuple)):
            return [float(part) for part in text.split(",")]
        return text.strip().strip('"')

    def measured(self, node, value):
        if self.noise != 0.0 and node.startswith("MEAS") and isinstance(value, float):
            return value + random.uniform(-self.noise, self.noise)
        return value

    def pop_error(self):
        if not self.errors:
            return '+0,"No error"'
        code, message = self.errors.popleft()
        return '%+d,"%s"' % (code, message)

    def execute(self, command):
        """Returns the response, or None when the command produces no answer."""
        with self.lock:
            return self._execute(command)

    def _execute(self, command):
        command = command.strip()
        if command == "":
            return None

        upper = self.normalize(command)
        if upper == "*IDN?":
            return self.identity
        if upper == "*RST":
            self.values = dict(self.defaults)
            return None
        if upper == "*CLS":
            self.errors.clear()
            return None
        if upper == "*OPC?":
            return "1"
        if upper == "*WAI":
            return None
        if upper in ("SYST:ERR?", "SYSTEM:ERROR?"):
            return self.pop_error()

        if command.endswith("?"):
            node = self.normalize(command[:-1])
            if node not in self.values:
                # an undefined header is queued and left unanswered, which is what
                # a real instrument does - the client is expected to time out
                self.errors.append((-113, "Undefined header"))
                return None
            return self.format_value(self.measured(node, self.values[node]))

        node, _, text = command.partition(" ")
        node = self.normalize(node)
        if node not in self.values:
            self.errors.append((-113, "Undefined header"))
            return None
        if text.strip() == "":
            self.errors.append((-109, "Missing parameter"))
            return None
        try:
            self.values[node] = self.parse_value(text, self.values[node])
        except ValueError:
            self.errors.append((-104, "Data type error"))
        return None


class ScpiHandler(socketserver.StreamRequestHandler):

    def handle(self):
        engine = self.server.engine
        terminator = self.server.write_termination.encode()
        while True:
            try:
                line = self.rfile.readline()
            except OSError:
                return
            if not line:
                return
            response = engine.execute(line.decode("utf-8", errors="replace"))
            if response is not None:
                try:
                    self.wfile.write(response.encode("utf-8") + terminator)
                except OSError:
                    return


class ScpiServer(socketserver.ThreadingTCPServer):
    # without this a restart fails with "address already in use" for as long as
    # the previous connections linger in TIME_WAIT
    allow_reuse_address = True
    daemon_threads = True


class VisaSimulator(Device, metaclass=DeviceMeta):

    host = device_property(dtype=str, default_value="127.0.0.1")
    port = device_property(dtype=int, default_value=5025)
    identity = device_property(dtype=str, default_value="SCADAWire,VisaSimulator,0,0.1.0")
    write_termination = device_property(dtype=str, default_value="\n")
    noise = device_property(dtype=float, default_value=0.0)
    init_values = device_property(dtype=str, default_value="")

    _engine = None
    _server = None
    _server_thread = None

    @attribute
    def time(self):
        return time.time()

    @attribute(dtype=int)
    def error_queue_length(self):
        return len(self._engine.errors)

    @command(dtype_in=str, dtype_out=str)
    def execute(self, command):
        """Drive the simulated instrument directly, without going through tcp."""
        response = self._engine.execute(command)
        return "" if response is None else response

    @command()
    def reset(self):
        self._engine.execute("*RST")
        self._engine.execute("*CLS")

    # tango properties carry the escape sequence literally, "\n" arrives as two characters
    def unescape(self, text):
        return str(text).encode().decode("unicode_escape")

    def init_device(self):
        self.set_state(DevState.INIT)
        self.get_device_properties(self.get_device_class())
        self._stop_server()

        values = dict(DEFAULT_VALUES)
        if self.init_values != "":
            try:
                values.update(json.loads(self.init_values))
            except JSONDecodeError as e:
                self.error_stream("Failed to parse init_values JSON: %s", e)

        self._engine = ScpiEngine(self.identity, values, self.noise)

        try:
            self._server = ScpiServer((self.host, self.port), ScpiHandler)
            self._server.engine = self._engine
            self._server.write_termination = self.unescape(self.write_termination)
            # serve_forever blocks, so it has to run in a thread: init_device
            # must return for the device to be exported
            self._server_thread = threading.Thread(
                target=self._server.serve_forever, daemon=True,
            )
            self._server_thread.start()
            self.info_stream("SCPI server started on %s:%s", self.host, self.port)
        except Exception as e:
            self.error_stream("Failed to start SCPI server: %s", e)
            self.set_state(DevState.FAULT)
            return

        self.set_state(DevState.ON)

    def _stop_server(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._server_thread is not None:
            self._server_thread.join(timeout=5)
            self._server_thread = None

    def delete_device(self):
        self._stop_server()
        self.info_stream("SCPI server stopped")


if __name__ == "__main__":
    deviceServerName = os.getenv("DEVICE_SERVER_NAME", "VisaSimulator")
    run({deviceServerName: VisaSimulator})
