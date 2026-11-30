"""Poll named measurements from an inverter using a device profile."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from time import sleep as default_sleep

from rainbow_energy_modbus_client.decode import DecodeError, Measurement, decode_register
from rainbow_energy_modbus_client.device import (
    BatchError,
    RegisterTransport,
    WriteValue,
    read_measurement,
    read_measurements,
    write_measurements,
)
from rainbow_energy_modbus_client.encode import EncodeError, encode_register
from rainbow_energy_modbus_client.profiles import DeviceProfile, RegisterDefinition
from rainbow_energy_modbus_client.reader import RegisterReadError, RegisterWriteError

_DEFAULT_WRITE_ATTEMPTS = 3
_DEFAULT_WRITE_SETTLE_SECONDS = 0.2


class ClientError(RuntimeError):
    """Raised when a client poll or write cannot complete."""


class Client:
    """Read and write configured measurements on an inverter."""

    def __init__(
        self,
        reader: RegisterTransport,
        profile: DeviceProfile,
        keys: Sequence[str],
    ) -> None:
        """Bind a Modbus transport, profile, and the keys to poll."""
        keys = tuple(keys)
        if not keys:
            raise ValueError("keys must not be empty")
        self._reader = reader
        self._profile = profile
        self._keys = keys

    def poll(
        self,
        *,
        on_error: Callable[[ClientError], None] | None = None,
    ) -> tuple[Measurement, ...]:
        """Fetch and decode one reading for each configured key.

        When a Modbus batch or leaf decode fails but other measurements
        succeed, report the failure via *on_error* and still return the
        successful readings.
        """
        def report_partial_error(error: BatchError) -> None:
            assert on_error is not None
            client_error = ClientError("failed to read measurement")
            client_error.__cause__ = error
            on_error(client_error)

        try:
            return read_measurements(
                self._reader,
                self._profile,
                self._keys,
                on_error=report_partial_error if on_error is not None else None,
            )
        except (RegisterReadError, DecodeError, KeyError, LookupError) as error:
            raise ClientError("failed to poll measurements") from error

    def write(
        self,
        values: Mapping[str, WriteValue],
        *,
        verify: bool = True,
        attempts: int = _DEFAULT_WRITE_ATTEMPTS,
        settle: float = _DEFAULT_WRITE_SETTLE_SECONDS,
    ) -> None:
        """Encode and write registers; by default read back until they stick."""
        if attempts < 1:
            raise ValueError("attempts must be at least 1")

        definitions = {register.key: register for register in self._profile.registers}
        verify_error: ClientError | None = None
        for _ in range(attempts):
            try:
                write_measurements(self._reader, self._profile, values)
            except (
                RegisterWriteError,
                RegisterReadError,
                EncodeError,
                KeyError,
                ValueError,
            ) as error:
                raise ClientError("failed to write measurements") from error
            if not verify:
                return
            if settle > 0:
                default_sleep(settle)
            verify_error = self._verify_writes(values, definitions)
            if verify_error is None:
                return
        assert verify_error is not None
        raise verify_error

    def _verify_writes(
        self,
        values: Mapping[str, WriteValue],
        definitions: Mapping[str, RegisterDefinition],
    ) -> ClientError | None:
        """Return a ClientError if any key did not stick, else None."""
        for key, value in values.items():
            definition = definitions[key]
            expected = decode_register(
                definition, encode_register(definition, value)
            ).value
            try:
                actual = read_measurement(self._reader, self._profile, key).value
            except (RegisterReadError, DecodeError, KeyError, LookupError) as error:
                failure = ClientError(f"failed to verify write for {key}")
                failure.__cause__ = error
                return failure
            if actual != expected:
                return ClientError(
                    f"write not confirmed for {key}: "
                    f"expected {expected!r}, got {actual!r}"
                )
        return None

    def run(
        self,
        interval: float,
        *,
        iterations: int | None = None,
        sleep: Callable[[float], None] = default_sleep,
        on_error: Callable[[ClientError], None] | None = None,
    ) -> Iterator[tuple[Measurement, ...]]:
        """Yield successive polls, sleeping between them by interval seconds.

        When iterations is None, poll until the consumer stops iterating.
        Poll failures raise ClientError from poll(); run catches them, optionally
        reports via on_error, skips yielding that cycle, and continues.
        Partial batch or decode failures are reported via on_error without
        skipping the successful measurements from that cycle.
        """
        completed = 0
        while True:
            try:
                yield self.poll(on_error=on_error)
            except ClientError as error:
                if on_error is not None:
                    on_error(error)
            completed += 1
            if iterations is not None and completed >= iterations:
                break
            sleep(interval)
