"""
Spec Manager - YAML specification handling for RTL designs.

This module provides utilities for creating, reading, validating, and 
managing design specifications in YAML format.
"""

import os
import math
import re
import yaml
from typing import Dict, Any, Optional, List, Union
from dataclasses import dataclass, field, asdict
from datetime import datetime


@dataclass
class PortSpec:
    """Specification for a single port."""
    name: str
    direction: str  # 'input' or 'output'
    type: str = "logic"
    width: Optional[Any] = None  # Can be int (e.g., 8) or str (e.g., "WIDTH-1:0") for parameterized
    description: str = ""
    
    def to_dict(self) -> Dict[str, Any]:
        d = {"name": self.name, "direction": self.direction, "type": self.type}
        # Handle both integer widths and parameterized string expressions
        if self.width is not None:
            if isinstance(self.width, int):
                if self.width > 1:
                    d["width"] = self.width
            else:
                # String expression like "WIDTH-1:0" - always include
                d["width"] = self.width
        if self.description:
            d["description"] = self.description
        return d


@dataclass 
class DesignSpec:
    """Complete design specification."""
    module_name: str
    description: str
    tech_node: str = "SkyWater 130HD"
    clock_period_ns: float = 10.0
    ports: List[PortSpec] = field(default_factory=list)
    parameters: Dict[str, Any] = field(default_factory=dict)
    module_signature: str = ""
    behavioral_description: str = ""
    sample_io: Dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    
    def to_yaml_dict(self) -> Dict[str, Any]:
        """Convert to YAML-compatible dictionary."""
        spec_dict = {
            self.module_name: {
                "description": self.description,
                "tech_node": self.tech_node,
                "clock_period": f"{self.clock_period_ns}ns",
                "ports": [p.to_dict() for p in self.ports],
            }
        }
        
        inner = spec_dict[self.module_name]
        
        if self.parameters:
            inner["parameters"] = self.parameters
            
        if self.module_signature:
            inner["module_signature"] = self.module_signature
            
        if self.behavioral_description:
            inner["behavioral_description"] = self.behavioral_description
            
        if self.sample_io:
            inner["sample_io"] = self.sample_io
            
        inner["created_at"] = self.created_at
        
        return spec_dict
    
    def to_yaml(self) -> str:
        """Convert to YAML string."""
        return yaml.dump(self.to_yaml_dict(), default_flow_style=False, sort_keys=False, allow_unicode=True)
    
    def generate_module_signature(self) -> str:
        """Generate Verilog module signature from ports."""
        if self.module_signature:
            return self.module_signature
            
        # Build parameter list
        param_str = ""
        if self.parameters:
            param_list = [f"parameter {k} = {v}" for k, v in self.parameters.items()]
            sep = ',\n    '
            param_str = f" #(\n    {sep.join(param_list)}\n)"
        
        # Build port list
        port_lines = []
        for p in self.ports:
            # Handle both integer widths and string expressions
            if p.width is not None:
                if isinstance(p.width, int):
                    width_str = f"[{p.width-1}:0] " if p.width > 1 else ""
                else:
                    # String expression - use as-is (e.g., "WIDTH-1:0" -> "[WIDTH-1:0]")
                    width_str = f"[{p.width}] "
            else:
                width_str = ""
            port_lines.append(f"    {p.direction} {p.type} {width_str}{p.name}")
        
        ports_str = ",\n".join(port_lines)
        
        return f"module {self.module_name}{param_str} (\n{ports_str}\n);"
    
    def generate_sdc(self) -> str:
        """Generate SDC constraints from spec."""
        # Find clock port (usually named 'clk' or 'clock')
        clock_port = "clk"
        for p in self.ports:
            if p.direction == "input" and p.name.lower() in ["clk", "clock", "clk_i"]:
                clock_port = p.name
                break
        
        return f"create_clock -period {self.clock_period_ns} [get_ports {clock_port}]"


def _normalize_port_entry(port_data: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize the keys of a port dict: strip whitespace and stray quotes.

    Some tool-calling models intermittently emit literally-quoted keys
    (e.g. ``{'"name"': "clk"}``); without normalization every lookup misses
    and validation reports an unhelpful empty port name.
    """
    return {str(k).strip().strip('\'"'): v for k, v in port_data.items()}


#: Verilog-2001 identifier. A module name that is not one is malformed input.
_VERILOG_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


def parse_yaml_spec(yaml_content: str) -> DesignSpec:
    """
    Parse YAML content into a DesignSpec object.

    Args:
        yaml_content: YAML string content

    Returns:
        DesignSpec object
    """
    data = yaml.safe_load(yaml_content)

    if not data:
        raise ValueError("Empty YAML content")

    if not isinstance(data, dict):
        raise ValueError(
            f"Invalid spec YAML: expected a top-level mapping, got {type(data).__name__}"
        )

    # Get the top-level key (module name)
    module_name = list(data.keys())[0]

    # A module name is an IDENTIFIER, and every consumer treats it as one —
    # including the ones that build a filename out of it. Validating here means
    # that holds by construction rather than at each call site: an adopted YAML
    # keyed "../../pwned" used to produce a spec whose module_name escaped the
    # workspace when written. Verilog's own identifier rule is the right shape;
    # anything else is malformed input, not a path.
    if not isinstance(module_name, str) or not _VERILOG_IDENTIFIER.fullmatch(module_name):
        raise ValueError(
            f"Invalid spec YAML: the top-level key is the module name and must be a "
            f"Verilog identifier (letter or underscore, then letters, digits, "
            f"underscores or $). Got {module_name!r}."
        )

    spec_data = data[module_name]

    if not isinstance(spec_data, dict):
        # Flat hand-written YAML (e.g. "module_name: counter" at top level)
        # lands here — say so instead of AttributeError'ing on .get below.
        raise ValueError(
            f"Invalid spec YAML: expected a mapping under '{module_name}', got "
            f"{type(spec_data).__name__}. Spec fields (description, clock_period, "
            f"ports, ...) must be nested under the module name, not written as "
            f"flat top-level keys."
        )

    # Parse clock period (handle "1.1ns" format)
    clock_str = spec_data.get("clock_period", "10ns")
    clock_period = float(str(clock_str).replace("ns", "").strip())

    # Parse ports
    ports = []
    ports_data = spec_data.get("ports", [])
    if not isinstance(ports_data, list):
        raise ValueError(
            f"Invalid spec YAML: 'ports' should be a list of mappings, got "
            f"{type(ports_data).__name__}"
        )
    for idx, port_data in enumerate(ports_data, start=1):
        if not isinstance(port_data, dict):
            raise ValueError(
                f"Invalid spec YAML: ports entry {idx} should be a mapping "
                f"(name/direction/...), got {type(port_data).__name__}"
            )
        port_data = _normalize_port_entry(port_data)
        port = PortSpec(
            name=port_data.get("name", ""),
            direction=port_data.get("direction", "input"),
            type=port_data.get("type", "logic"),
            width=port_data.get("width"),
            description=port_data.get("description", "")
        )
        ports.append(port)
    
    return DesignSpec(
        module_name=module_name,
        description=spec_data.get("description", ""),
        tech_node=spec_data.get("tech_node", "SkyWater 130HD"),
        clock_period_ns=clock_period,
        ports=ports,
        parameters=spec_data.get("parameters", {}),
        module_signature=spec_data.get("module_signature", ""),
        behavioral_description=spec_data.get("behavioral_description", ""),
        sample_io=spec_data.get("sample_io", spec_data.get("sample_usage", {})),
        created_at=spec_data.get("created_at", datetime.now().isoformat())
    )


def load_yaml_file(filepath: str) -> DesignSpec:
    """Load a YAML spec from file."""
    with open(filepath, "r", encoding="utf-8") as f:
        return parse_yaml_spec(f.read())


def save_yaml_file(spec: DesignSpec, filepath: str) -> str:
    """Save a DesignSpec to a YAML file."""
    yaml_content = spec.to_yaml()
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(yaml_content)
    return filepath


_PARAM_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
_EXPR_TOKEN_RE = re.compile(
    r"\s*("
    r"\d*'[sS]?[bBoOdDhH][0-9a-fA-FxXzZ_?]+"   # sized/based literal: 8'hFF, 'b1
    r"|'[01xXzZ](?![0-9A-Za-z_])"             # SV unbased fill: '0, '1, 'x
    r"|\d[\d_]*\.\d+(?:[eE][+-]?\d+)?|\d[\d_]*[eE][+-]?\d+"  # real
    r"|\d[\d_]*"                              # decimal
    r'|"(?:[^"\\]|\\.)*"'                    # string literal, escapes allowed
    r"|\$?[A-Za-z_][A-Za-z0-9_$]*"           # identifier / $clog2
    r"|<<<|>>>|<<|>>|<=|>=|===|!==|==|!=|&&|\|\||\*\*"
    r"|[-+*/%()<>!&|^~?:,{}\[\]]"
    r")"
)


def _is_constant_expression(text: str) -> bool:
    """A Verilog constant expression, lexically: literals, identifiers (other
    parameters), $functions, operators and brackets, with an operator between
    any two operands. Prose like "baud rate in Hz" tokenizes as four adjacent
    identifiers and is rejected; "WIDTH*2", "$clog2(DEPTH)", "8'hFF" and
    "\"FAST\"" pass. Not a full parser: a malformed expression that slips
    through still fails at compile, where it always did."""
    pos, prev_operand, tokens = 0, False, 0
    text = text.strip()
    while pos < len(text):
        m = _EXPR_TOKEN_RE.match(text, pos)
        if not m or m.end() == pos:
            return False
        tok = m.group(1)
        pos = m.end()
        tokens += 1
        operand = tok[0].isalnum() or tok[0] in "_$\"'"
        if operand and prev_operand:
            return False
        if tok == "(" and prev_operand:
            prev_operand = False  # function call: $clog2(  / f(
            continue
        prev_operand = operand or tok in (")", "]", "}")
    # "8 +" ends on an operator: not an expression.
    return tokens > 0 and prev_operand


def parameter_errors(parameters: Any) -> List[str]:
    """Why each parameter can't be pasted into a module header, if it can't."""
    if not parameters:
        return []
    if not isinstance(parameters, dict):
        return [f"parameters must be a mapping of name to value, got {type(parameters).__name__}"]
    errors: List[str] = []
    for name, value in parameters.items():
        if not isinstance(name, str) or not _PARAM_NAME_RE.match(name):
            errors.append(f"Parameter name {name!r} is not a Verilog identifier")
            continue
        if isinstance(value, bool):
            errors.append(f"Parameter {name} = {value!r}: use 1 or 0, not a boolean")
        elif isinstance(value, float) and not math.isfinite(value):
            errors.append(f"Parameter {name} = {value!r} is not a finite number")
        elif isinstance(value, (int, float)):
            continue
        elif isinstance(value, str) and _is_constant_expression(value):
            continue
        else:
            errors.append(
                f"Parameter {name} = {value!r} is not a Verilog constant (a number, "
                "a literal like 8'hFF, a quoted string, or an expression such as "
                "WIDTH*2). It becomes the parameter's default in the module "
                "signature; put explanations in behavioral_description."
            )
    return errors


def validate_spec(spec: DesignSpec) -> Dict[str, Any]:
    """
    Validate a design specification.
    
    Returns:
        Dict with 'valid' bool and 'errors' list
    """
    errors = []
    warnings = []
    
    # Required fields
    if not spec.module_name:
        errors.append("Module name is required")
    elif not spec.module_name[0].isalpha():
        errors.append("Module name must start with a letter")
        
    if not spec.description:
        warnings.append("Description is empty")
    
    # Port validation
    if not spec.ports:
        errors.append("At least one port is required")
    else:
        port_names = set()
        has_clock = False
        
        for port in spec.ports:
            if not port.name:
                errors.append("Port name cannot be empty")
            elif port.name in port_names:
                errors.append(f"Duplicate port name: {port.name}")
            else:
                port_names.add(port.name)
                
            if port.direction not in ["input", "output", "inout"]:
                errors.append(f"Invalid port direction for {port.name}: {port.direction}")
                
            if port.name.lower() in ["clk", "clock"]:
                has_clock = True
        
        if not has_clock:
            warnings.append("No clock port detected (expected 'clk' or 'clock')")
    
    errors.extend(parameter_errors(spec.parameters))

    # Clock period validation
    if spec.clock_period_ns <= 0:
        errors.append("Clock period must be positive")
    elif spec.clock_period_ns < 1:
        warnings.append(f"Very aggressive clock period: {spec.clock_period_ns}ns")
    
    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings
    }


def spec_to_prompt(spec: DesignSpec) -> str:
    """
    Convert a DesignSpec to a natural language prompt for the RTL coder.
    
    This is used internally when the agent needs to generate RTL from a spec.
    """
    prompt_parts = [
        f"Design a Verilog module named `{spec.module_name}`.",
        f"\n**Description**: {spec.description}",
        f"\n**Target Technology**: {spec.tech_node}",
        f"\n**Clock Period**: {spec.clock_period_ns}ns",
    ]
    
    # Parameters
    if spec.parameters:
        param_str = ", ".join([f"{k}={v}" for k, v in spec.parameters.items()])
        prompt_parts.append(f"\n**Parameters**: {param_str}")
    
    # Ports
    prompt_parts.append("\n**Ports**:")
    for port in spec.ports:
        # Handle both integer widths and string expressions
        if port.width is not None:
            if isinstance(port.width, int):
                width_str = f"[{port.width-1}:0]" if port.width > 1 else ""
            else:
                width_str = f"[{port.width}]"
        else:
            width_str = ""
        desc_str = f" - {port.description}" if port.description else ""
        prompt_parts.append(f"  - `{port.direction} {port.type} {width_str} {port.name}`{desc_str}")
    
    # Module signature (if provided)
    if spec.module_signature:
        prompt_parts.append(f"\n**Required Module Signature** (MUST match exactly):\n```verilog\n{spec.module_signature}\n```")
    
    # Behavioral description
    if spec.behavioral_description:
        prompt_parts.append(f"\n**Behavioral Requirements**:\n{spec.behavioral_description}")
    
    # Sample I/O
    if spec.sample_io:
        prompt_parts.append(f"\n**Sample I/O for verification**: {spec.sample_io}")
    
    return "\n".join(prompt_parts)


def create_spec_from_dict(data: Dict[str, Any]) -> DesignSpec:
    """
    Create a DesignSpec from a dictionary (useful for tool calls).
    
    Expected format:
    {
        "module_name": "counter",
        "description": "8-bit counter",
        "clock_period_ns": 10.0,
        "ports": [
            {"name": "clk", "direction": "input"},
            {"name": "count", "direction": "output", "width": 8}
        ]
    }
    """
    ports = [
        PortSpec(
            name=p.get("name", ""),
            direction=p.get("direction", "input"),
            type=p.get("type", "logic"),
            width=p.get("width"),
            description=p.get("description", "")
        )
        for p in (_normalize_port_entry(pd) for pd in data.get("ports", []))
    ]
    
    return DesignSpec(
        module_name=data.get("module_name", "design"),
        description=data.get("description", ""),
        tech_node=data.get("tech_node", "SkyWater 130HD"),
        clock_period_ns=data.get("clock_period_ns", 10.0),
        ports=ports,
        parameters=data.get("parameters", {}),
        module_signature=data.get("module_signature", ""),
        behavioral_description=data.get("behavioral_description", ""),
        sample_io=data.get("sample_io", {})
    )
