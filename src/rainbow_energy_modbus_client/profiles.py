"""Load generic Modbus device profiles from YAML files."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

_MAX_MODBUS_ADDRESS = 65535
_MAX_BATCH_COUNT = 125
_BITS_PER_REGISTER = 16
_DATA_TYPE_COUNTS: dict[str, int | None] = {
    "uint16": 1,
    "int16": 1,
    "uint32": 2,
    "int32": 2,
    "float32": 2,
    "protocol": 1,
    "time": 1,
    "datetime": 3,
    "string": None,
    "math": None,
    "fault": None,
}
_NON_EMPTY_STRING_SCHEMA = {"type": "string", "pattern": r"\S"}
_SOURCE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["key", "factor"],
    "properties": {
        "key": _NON_EMPTY_STRING_SCHEMA,
        "factor": {
            "type": "number",
            "not": {"const": 0},
        },
    },
}
_BITS_SCHEMA = {
    "type": "object",
    "minProperties": 1,
    "additionalProperties": _NON_EMPTY_STRING_SCHEMA,
}
_VARIABLE_COUNT = {
    "type": "integer",
    "minimum": 1,
    "maximum": _MAX_BATCH_COUNT,
}
# Shared by register `aggregate` and site_totals source `aggregate`.
_AGGREGATE_MODES = ("sum", "mean", "first")


def _forbid(*fields: str) -> dict[str, Any]:
    """Build a JSON Schema clause that rejects the given fields."""
    if len(fields) == 1:
        return {"not": {"required": [fields[0]]}}
    return {
        "not": {
            "anyOf": [{"required": [field]} for field in fields],
        }
    }


def _if_data_type(data_type: str | Mapping[str, Any], then: Mapping[str, Any]) -> dict[str, Any]:
    """Build an if/then rule keyed on data_type."""
    data_type_schema: Mapping[str, Any]
    if isinstance(data_type, str):
        data_type_schema = {"const": data_type}
    else:
        data_type_schema = data_type
    return {
        "if": {
            "properties": {"data_type": data_type_schema},
            "required": ["data_type"],
        },
        "then": dict(then),
    }


def _scale_one(**extra: Any) -> dict[str, Any]:
    """Require scale == 1, optionally merging extra then-clause fields."""
    properties = {"scale": {"const": 1}, **extra.pop("properties", {})}
    return {"properties": properties, **extra}


def _fixed_count_rule(data_type: str, required_count: int) -> dict[str, Any]:
    """Constrain count (and word_order) for fixed-width data types."""
    properties: dict[str, Any] = {"count": {"const": required_count}}
    if required_count == 2:
        properties["word_order"] = {
            "type": "string",
            "enum": ["big", "little"],
        }
        then: dict[str, Any] = {
            "properties": properties,
            "required": ["count", "word_order"],
            **_forbid("bitmask"),
        }
    elif required_count == 1:
        then = {
            "properties": properties,
            **_forbid("word_order"),
        }
    else:
        then = {
            "properties": properties,
            "required": ["count"],
            **_forbid("bitmask", "word_order"),
        }
    return _if_data_type(data_type, then)


_REGISTER_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "key",
        "name",
        "data_type",
        "unit",
        "access",
    ],
    "properties": {
        "key": _NON_EMPTY_STRING_SCHEMA,
        "name": _NON_EMPTY_STRING_SCHEMA,
        "function": {
            "type": "string",
            "enum": ["holding", "input"],
        },
        "scale": {
            "type": "number",
            "not": {"const": 0},
        },
        "unit": {
            "type": "string",
            "anyOf": [
                {"const": ""},
                {"pattern": r"\S"},
            ],
        },
        "access": {
            "type": "string",
            "enum": ["read", "write"],
        },
        "poll_group": {
            "type": "string",
            "enum": ["live", "background"],
        },
        "aggregate": {
            "type": "string",
            "enum": list(_AGGREGATE_MODES),
        },
        "word_order": {},
        "address": {
            "type": "integer",
            "minimum": 0,
            "maximum": _MAX_MODBUS_ADDRESS,
        },
        "addresses": {
            "type": "array",
            "minItems": 2,
            "maxItems": 2,
            "uniqueItems": True,
            "items": {
                "type": "integer",
                "minimum": 0,
                "maximum": _MAX_MODBUS_ADDRESS,
            },
        },
        "data_type": {
            "type": "string",
            "enum": list(_DATA_TYPE_COUNTS),
        },
        "count": _VARIABLE_COUNT,
        "bitmask": {
            "type": "integer",
            "minimum": 1,
            "maximum": _MAX_MODBUS_ADDRESS,
        },
        "offset": {
            "type": "number",
        },
        "min": {
            "type": "number",
        },
        "max": {
            "type": "number",
        },
        "step": {
            "type": "number",
            "exclusiveMinimum": 0,
        },
        "options": {
            "type": "object",
            "minProperties": 1,
            "additionalProperties": _NON_EMPTY_STRING_SCHEMA,
        },
        "binary": {
            "type": "boolean",
            "const": True,
        },
        "bits": _BITS_SCHEMA,
        "sources": {
            "type": "array",
            "minItems": 1,
            "items": _SOURCE_SCHEMA,
        },
        "no_negative": {"type": "boolean"},
        "absolute": {"type": "boolean"},
    },
    "allOf": [
        *(_fixed_count_rule(data_type, count)
          for data_type, count in _DATA_TYPE_COUNTS.items()
          if count is not None),
        _if_data_type(
            {"not": {"const": "math"}},
            {
                "required": ["function", "scale"],
                "oneOf": [
                    {
                        "required": ["address"],
                        **_forbid("addresses"),
                    },
                    {
                        "required": ["addresses"],
                        "properties": {
                            "data_type": {
                                "enum": ["uint32", "int32", "float32"],
                            },
                        },
                        **_forbid("address"),
                    },
                ],
                **_forbid("sources", "no_negative", "absolute"),
            },
        ),
        _if_data_type(
            "string",
            {
                "required": ["count"],
                **_scale_one(
                    properties={"count": _VARIABLE_COUNT},
                    **_forbid(
                        "bitmask",
                        "word_order",
                        "offset",
                        "options",
                        "binary",
                        "bits",
                    ),
                ),
            },
        ),
        _if_data_type(
            "fault",
            {
                "required": ["count", "bits"],
                **_scale_one(
                    properties={"count": _VARIABLE_COUNT},
                    **_forbid(
                        "bitmask",
                        "word_order",
                        "offset",
                        "options",
                        "binary",
                    ),
                ),
            },
        ),
        *(
            _if_data_type(
                data_type,
                _scale_one(
                    **_forbid("bitmask", "offset", "options", "binary", "bits"),
                ),
            )
            for data_type in ("protocol", "time")
        ),
        _if_data_type(
            "datetime",
            _scale_one(**_forbid("offset", "options", "binary", "bits")),
        ),
        _if_data_type(
            "math",
            {
                "required": ["sources"],
                **_forbid(
                    "address",
                    "addresses",
                    "function",
                    "scale",
                    "count",
                    "word_order",
                    "bitmask",
                    "offset",
                    "options",
                    "binary",
                    "bits",
                ),
            },
        ),
        {
            "if": {"required": ["options"]},
            "then": _scale_one(**_forbid("offset", "binary", "bits")),
        },
        {
            "if": {"required": ["binary"]},
            "then": _scale_one(**_forbid("offset", "options", "bits")),
        },
        {
            "if": {"required": ["bits"]},
            "then": {
                "properties": {"data_type": {"const": "fault"}},
            },
        },
    ],
}
_SITE_TOTAL_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["key", "name", "unit", "sources"],
    "properties": {
        "key": _NON_EMPTY_STRING_SCHEMA,
        "name": _NON_EMPTY_STRING_SCHEMA,
        "unit": {
            "type": "string",
            "anyOf": [
                {"const": ""},
                {"pattern": r"\S"},
            ],
        },
        "sources": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["key", "aggregate"],
                "properties": {
                    "key": _NON_EMPTY_STRING_SCHEMA,
                    "aggregate": {
                        "type": "string",
                        "enum": list(_AGGREGATE_MODES),
                    },
                },
            },
        },
    },
}
_PROFILE_VALIDATOR = Draft202012Validator(
    {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": ["manufacturer", "model", "registers"],
        "properties": {
            "manufacturer": _NON_EMPTY_STRING_SCHEMA,
            "model": _NON_EMPTY_STRING_SCHEMA,
            "registers": {
                "type": "array",
                "minItems": 1,
                "items": _REGISTER_SCHEMA,
            },
            "site_totals": {
                "type": "array",
                "minItems": 1,
                "items": _SITE_TOTAL_SCHEMA,
            },
        },
    }
)


class ProfileError(ValueError):
    """Raised when a device profile is invalid."""


@dataclass(frozen=True, slots=True)
class MathSource:
    """One weighted input to a math register."""

    key: str
    factor: float


@dataclass(frozen=True, slots=True)
class SiteTotalSource:
    """One register contribution to a site-level total."""

    key: str
    aggregate: str


@dataclass(frozen=True, slots=True)
class SiteTotalDefinition:
    """Named site total composed from register keys across inverters."""

    key: str
    name: str
    unit: str
    sources: tuple[SiteTotalSource, ...]


@dataclass(frozen=True, slots=True)
class RegisterDefinition:
    """Describe how one named value is stored in a Modbus register."""

    key: str
    name: str
    data_type: str
    unit: str
    access: str
    address: int | None = None
    addresses: tuple[int, ...] | None = None
    function: str | None = None
    scale: float | None = None
    count: int = 1
    word_order: str | None = None
    bitmask: int | None = None
    offset: float | None = None
    min: float | None = None
    max: float | None = None
    step: float | None = None
    options: dict[int, str] | None = None
    binary: bool = False
    bits: dict[int, str] | None = None
    sources: tuple[MathSource, ...] | None = None
    no_negative: bool = False
    absolute: bool = False
    poll_group: str = "live"
    aggregate: str | None = None


@dataclass(frozen=True, slots=True)
class DeviceProfile:
    """Describe a device model and its available Modbus registers."""

    manufacturer: str
    model: str
    registers: tuple[RegisterDefinition, ...]
    site_totals: tuple[SiteTotalDefinition, ...] = ()


def keys_for_poll_group(profile: DeviceProfile, poll_group: str) -> tuple[str, ...]:
    """Return register keys assigned to *poll_group*."""
    return tuple(
        register.key
        for register in profile.registers
        if register.poll_group == poll_group
    )


def registers_with_aggregate(profile: DeviceProfile) -> tuple[RegisterDefinition, ...]:
    """Return registers that participate in site-level totals."""
    return tuple(
        register for register in profile.registers if register.aggregate is not None
    )


def site_total_source_keys(profile: DeviceProfile) -> tuple[str, ...]:
    """Return unique register keys referenced by site_totals, in order."""
    seen: set[str] = set()
    keys: list[str] = []
    for site_total in profile.site_totals:
        for source in site_total.sources:
            if source.key in seen:
                continue
            seen.add(source.key)
            keys.append(source.key)
    return tuple(keys)


def _schema_error(scope: str, error: ValidationError) -> ProfileError:
    """Add profile context to a JSON Schema validation error."""
    path = [str(part) for part in error.path]
    location = f" {'.'.join(path)}" if path else ""
    return ProfileError(f"{scope}{location}: {error.message}")


def _validate_register_range(index: int, register_data: Mapping) -> None:
    """Validate a register range that JSON Schema cannot express."""
    if register_data["data_type"] == "math":
        return
    count = cast(int, register_data.get("count", 1))
    if "addresses" in register_data:
        addresses = cast(list[int], register_data["addresses"])
        if len(addresses) != count:
            raise ProfileError(
                f"register {index} addresses length must equal count ({count})"
            )
    else:
        address = cast(int, register_data["address"])
        if address + count - 1 > _MAX_MODBUS_ADDRESS:
            raise ProfileError(
                f"register {index} range exceeds address {_MAX_MODBUS_ADDRESS}"
            )
    if "min" in register_data and "max" in register_data:
        minimum = cast(float, register_data["min"])
        maximum = cast(float, register_data["max"])
        if maximum < minimum:
            raise ProfileError(
                f"register {index} max must be >= min"
            )


def _normalize_options(register_data: dict[str, Any]) -> None:
    """Convert option map keys from YAML strings to integers."""
    if "options" not in register_data:
        return
    register_data["options"] = {
        int(key): value for key, value in register_data["options"].items()
    }


def _normalize_bits(index: int, register_data: dict[str, Any]) -> None:
    """Convert bit labels and reject numbers outside the register width."""
    if "bits" not in register_data:
        return
    bits = {int(key): value for key, value in register_data["bits"].items()}
    count = cast(int, register_data["count"])
    max_bit = count * _BITS_PER_REGISTER
    for bit in bits:
        if bit < 1 or bit > max_bit:
            raise ProfileError(
                f"register {index} bit {bit} out of range 1..{max_bit}"
            )
    register_data["bits"] = bits


def _normalize_sources(register_data: dict[str, Any]) -> None:
    """Convert math source mappings into MathSource values."""
    if "sources" not in register_data:
        return
    register_data["sources"] = tuple(
        MathSource(key=source["key"], factor=source["factor"])
        for source in register_data["sources"]
    )


def _normalize_addresses(register_data: dict[str, Any]) -> None:
    """Convert a sparse address list into a tuple."""
    if "addresses" not in register_data:
        return
    register_data["addresses"] = tuple(register_data["addresses"])


def _claimed_addresses(register: RegisterDefinition) -> tuple[int, ...]:
    """Return Modbus addresses occupied by one leaf register."""
    if register.addresses is not None:
        return register.addresses
    assert register.address is not None
    return tuple(register.address + offset for offset in range(register.count))


def _load_register(index: int, register_data: Mapping) -> RegisterDefinition:
    """Load and validate one register definition."""
    _validate_register_range(index, register_data)
    data = dict(register_data)
    _normalize_options(data)
    _normalize_bits(index, data)
    _normalize_sources(data)
    _normalize_addresses(data)
    return RegisterDefinition(**data)


def _validate_math_sources(registers: tuple[RegisterDefinition, ...]) -> None:
    """Ensure math sources exist and do not form dependency cycles."""
    by_key = {register.key: register for register in registers}
    _validate_math_source_exists(by_key)
    _validate_math_source_cycles(by_key)


def _validate_math_source_exists(
    by_key: Mapping[str, RegisterDefinition],
) -> None:
    """Reject math sources that do not name a register in the profile."""
    for register in by_key.values():
        if register.sources is None:
            continue
        for source in register.sources:
            if source.key not in by_key:
                raise ProfileError(
                    f"math register {register.key} references unknown "
                    f"source key: {source.key}"
                )


def _validate_math_source_cycles(
    by_key: Mapping[str, RegisterDefinition],
) -> None:
    """Reject cyclic math → math dependency chains."""
    visiting: set[str] = set()
    visited: set[str] = set()
    stack: list[str] = []

    def visit(key: str) -> None:
        if key in visited:
            return
        register = by_key[key]
        if register.sources is None:
            visited.add(key)
            return
        if key in visiting:
            cycle_start = stack.index(key)
            cycle = stack[cycle_start:] + [key]
            raise ProfileError(
                "cyclic math sources: " + " -> ".join(cycle)
            )
        visiting.add(key)
        stack.append(key)
        for source in register.sources:
            visit(source.key)
        stack.pop()
        visiting.remove(key)
        visited.add(key)

    for key in by_key:
        visit(key)


def _validate_unique_keys(registers: tuple[RegisterDefinition, ...]) -> None:
    """Reject duplicate register keys, ignoring letter case."""
    seen_keys: set[str] = set()
    for register in registers:
        normalized_key = register.key.casefold()
        if normalized_key in seen_keys:
            raise ProfileError(f"duplicate register key: {register.key}")
        seen_keys.add(normalized_key)


def _validate_no_address_overlap(
    registers: tuple[RegisterDefinition, ...],
) -> None:
    """Reject overlapping same-function address claims."""
    occupied: dict[tuple[str, int], list[tuple[str, int | None]]] = {}
    for register in registers:
        if register.data_type == "math":
            continue
        assert register.function is not None
        for address in _claimed_addresses(register):
            space = (register.function, address)
            claims = occupied.setdefault(space, [])
            for existing_key, existing_mask in claims:
                if (
                    register.bitmask is None
                    or existing_mask is None
                    or register.bitmask & existing_mask
                ):
                    raise ProfileError(
                        "overlapping register addresses: "
                        f"{existing_key} and {register.key}"
                    )
            claims.append((register.key, register.bitmask))


def _validate_registers(registers: tuple[RegisterDefinition, ...]) -> None:
    """Run cross-register checks that need the full profile set."""
    _validate_unique_keys(registers)
    _validate_no_address_overlap(registers)
    _validate_math_sources(registers)


def _load_registers(registers_data: list[Mapping]) -> tuple[RegisterDefinition, ...]:
    """Load all register definitions in profile order."""
    registers = tuple(
        _load_register(index, register_data)
        for index, register_data in enumerate(registers_data)
    )
    _validate_registers(registers)
    return registers


def _load_site_total(site_total_data: Mapping) -> SiteTotalDefinition:
    """Load one site-total definition from validated YAML data."""
    return SiteTotalDefinition(
        key=site_total_data["key"],
        name=site_total_data["name"],
        unit=site_total_data["unit"],
        sources=tuple(
            SiteTotalSource(key=source["key"], aggregate=source["aggregate"])
            for source in site_total_data["sources"]
        ),
    )


def _validate_site_totals(
    registers: tuple[RegisterDefinition, ...],
    site_totals: tuple[SiteTotalDefinition, ...],
) -> None:
    """Ensure site totals name unique keys and reference existing registers."""
    register_keys = {register.key.casefold(): register.key for register in registers}
    seen_keys: set[str] = set()
    for site_total in site_totals:
        normalized = site_total.key.casefold()
        if normalized in seen_keys:
            raise ProfileError(f"duplicate site_total key: {site_total.key}")
        if normalized in register_keys:
            raise ProfileError(
                f"site_total key conflicts with register key: {site_total.key}"
            )
        seen_keys.add(normalized)
        for source in site_total.sources:
            if source.key.casefold() not in register_keys:
                raise ProfileError(
                    f"site_total {site_total.key} references unknown "
                    f"source key: {source.key}"
                )


def _load_site_totals(
    site_totals_data: list[Mapping] | None,
    registers: tuple[RegisterDefinition, ...],
) -> tuple[SiteTotalDefinition, ...]:
    """Load and validate optional site_totals from the profile."""
    if not site_totals_data:
        return ()
    site_totals = tuple(
        _load_site_total(site_total_data) for site_total_data in site_totals_data
    )
    _validate_site_totals(registers, site_totals)
    return site_totals


def build_device_profile(profile_data: object) -> DeviceProfile:
    """Validate parsed profile data and build a device profile."""
    try:
        _PROFILE_VALIDATOR.validate(profile_data)
    except ValidationError as error:
        raise _schema_error("profile", error) from error
    profile_mapping = cast(Mapping, profile_data)
    registers = _load_registers(cast(list[Mapping], profile_mapping["registers"]))
    site_totals = _load_site_totals(
        cast(list[Mapping] | None, profile_mapping.get("site_totals")),
        registers,
    )

    return DeviceProfile(
        manufacturer=profile_mapping["manufacturer"],
        model=profile_mapping["model"],
        registers=registers,
        site_totals=site_totals,
    )


def load_profile(path: str | Path) -> DeviceProfile:
    """Load and parse a YAML file into a device profile."""
    try:
        with Path(path).open(encoding="utf-8") as profile_file:
            profile_data = yaml.safe_load(profile_file)
    except yaml.YAMLError as error:
        raise ProfileError(f"Invalid YAML: {error}") from error

    return build_device_profile(profile_data)
