# tango-visa-simulator

scadawire/tango-controls simulator of a SCPI instrument.

# Structure

The integration makes use of the tango python binding to implement device driver functionality.
See also https://tango-controls.readthedocs.io/en/latest/development/device-api/python/index.html

The simulator serves scpi over a raw tcp socket, the transport behind the VISA resource
`TCPIP0::<host>::<port>::SOCKET`. It needs no protocol library: scadawire/tango-visa connects to it
through real pyvisa, so only the instrument at the far end is simulated. Gpib, usb and serial
instruments speak the same scpi on top of a different transport, so a driver verified against this
simulator differs only in its resource string.

# Configuration

| Property | Description |
| --- | --- |
| `host` / `port` | where the scpi server listens, `127.0.0.1:5025` by default |
| `identity` | the answer to `*IDN?` |
| `write_termination` | line terminator of the responses, `\n` by default |
| `noise` | amplitude of the jitter added to `MEAS:` values, `0.0` (deterministic) by default |
| `init_values` | JSON object of scpi node to value, merged over the defaults |

The simulated instrument starts with these nodes:

```json
{
  "MEAS:VOLT:DC": 1.234,
  "MEAS:CURR:DC": 0.056,
  "SOUR:VOLT": 0.0,
  "SOUR:FREQ": 1000.0,
  "OUTP:STAT": 0,
  "SYST:NAME": "simulator",
  "TRAC:DATA": [1.0, 2.0, 3.0, 4.0, 5.0]
}
```

A written value adopts the type of the value it replaces, so a node seeded with a float rejects a
string with a `-104,"Data type error"`, and a node seeded with a list is a comma separated trace.

# Supported commands

`*IDN?`, `*RST`, `*CLS`, `*OPC?`, `*WAI` and `SYST:ERR?`, plus a query (`NODE?`) and a set
(`NODE value`) for every configured node. Nodes are case insensitive and tolerate a leading colon.

An undefined header is queued as `-113,"Undefined header"` and left unanswered, which is what a real
instrument does -- the client is expected to run into its timeout.

# Commands

`execute` drives the simulated instrument directly without going through tcp, and `reset` restores
the initial values and clears the error queue.

# Usage

```bash
pip install -r requirements.txt
python VisaSimulator.py <instance>
```

Point scadawire/tango-visa at it with `resource=TCPIP0::127.0.0.1::5025::SOCKET`.
