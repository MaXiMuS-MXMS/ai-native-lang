"""Def-use slices and guarded edits for the study's flat, typed Python sources."""

import ast
import keyword
from collections import deque
from dataclasses import dataclass


@dataclass
class _Binding:
    type: str
    order: int
    expression: str
    reads: dict[str, ast.Name]


class PythonView:
    """Index the actual arguments and assignments in a single straight-line solve."""

    def __init__(self, source: str):
        self._source = source.encode("utf-8")
        # AST column offsets count UTF-8 bytes. Keep original newlines for edits.
        self._line_starts = [0]
        for line in self._source.splitlines(keepends=True):
            self._line_starts.append(self._line_starts[-1] + len(line))
        self._bindings: dict[str, _Binding] = {}

        module = ast.parse(source)
        if len(module.body) != 1 or not isinstance(module.body[0], ast.FunctionDef):
            raise ValueError("Expected one solve function")
        func = module.body[0]
        args = func.args
        if (func.name != "solve" or func.decorator_list or getattr(func, "type_params", ()) or args.vararg or args.kwarg
                or args.defaults or any(default is not None for default in args.kw_defaults)
                or not isinstance(func.returns, ast.Name) or func.returns.id != "int"):
            raise ValueError("Expected a plain solve function with required arguments and int return")
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
            if not isinstance(arg.annotation, ast.Name) or arg.annotation.id != "int":
                raise ValueError(f"Expected an int annotation on {arg.arg!r}")
            self._bind(arg.arg, "int", arg.arg, {})

        for statement in func.body[:-1]:
            if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
                target, value = statement.targets[0], statement.value
                annotation = None
            elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
                target, value = statement.target, statement.value
                annotation = statement.annotation
            else:
                raise ValueError("Expected one simple assignment per statement before the return")
            if not isinstance(target, ast.Name):
                raise ValueError("Expected an assignment to a single local name")
            value_type, reads = self._expression(value)
            if annotation is not None and (not isinstance(annotation, ast.Name) or annotation.id != value_type):
                raise ValueError(f"Annotation disagrees with the expression for {target.id!r}")
            start, end = self._span(value)
            self._bind(target.id, value_type, self._source[start:end].decode("utf-8"), reads)

        last = func.body[-1]
        if not isinstance(last, ast.Return) or not isinstance(last.value, ast.Name):
            raise ValueError("Expected a final return of a name")
        self.output = last.value.id
        if self.output not in self._bindings or self._bindings[self.output].type != "int":
            raise ValueError("The return must read a defined int")

    @property
    def node_ids(self) -> tuple[str, ...]:
        """Function parameters followed by local names in definition order."""
        return tuple(self._bindings)

    def _bind(self, name: str, value_type: str, expression: str, reads: dict[str, ast.Name]) -> None:
        if name in self._bindings:
            raise ValueError(f"Duplicate binding {name!r}")
        self._bindings[name] = _Binding(value_type, len(self._bindings), expression, reads)

    def _span(self, expr: ast.expr) -> tuple[int, int]:
        return (self._line_starts[expr.lineno - 1] + expr.col_offset,
                self._line_starts[expr.end_lineno - 1] + expr.end_col_offset)

    def _expression(self, expr: ast.expr) -> tuple[str, dict[str, ast.Name]]:
        reads = {}

        def operand(port: str, value: ast.expr) -> str:
            if isinstance(value, ast.Name):
                if value.id not in self._bindings:
                    raise ValueError(f"Read before definition: {value.id!r}")
                reads[port] = value
                return self._bindings[value.id].type
            if isinstance(value, ast.Constant) and type(value.value) in (int, bool):
                return type(value.value).__name__
            if (isinstance(value, ast.UnaryOp) and isinstance(value.op, (ast.UAdd, ast.USub))
                    and isinstance(value.operand, ast.Constant) and type(value.operand.value) is int):
                return "int"
            raise ValueError("Expected a local name or an integer or boolean literal as an operand")

        if isinstance(expr, ast.BinOp) and isinstance(expr.op, (ast.Add, ast.Sub, ast.Mult)):
            left, right = operand("left", expr.left), operand("right", expr.right)
            if (left, right) != ("int", "int"):
                raise ValueError("Arithmetic requires int operands")
            return "int", reads
        if isinstance(expr, ast.Compare) and len(expr.ops) == 1 and isinstance(expr.ops[0], (ast.Lt, ast.Eq)):
            left, right = operand("left", expr.left), operand("right", expr.comparators[0])
            if left != right or (isinstance(expr.ops[0], ast.Lt) and left != "int"):
                raise ValueError("Comparison operand types disagree")
            return "bool", reads
        if isinstance(expr, ast.IfExp):
            condition = operand("condition", expr.test)
            yes, no = operand("then", expr.body), operand("else", expr.orelse)
            if condition != "bool" or yes != no:
                raise ValueError("Expected a bool condition and two branches of the same type")
            return yes, reads
        return operand("value", expr), reads

    def slice(self, target: str, *, depth: int = 2, limit: int = 12) -> dict:
        """Read dependencies breadth-first, visiting each name once in operand order."""
        if not isinstance(target, str) or target not in self._bindings:
            raise ValueError(f"Unknown target {target!r}")
        if type(depth) is not int or not 0 <= depth <= 16:
            raise ValueError("depth must be an integer from 0 to 16")
        if type(limit) is not int or not 1 <= limit <= 64:
            raise ValueError("limit must be an integer from 1 to 64")

        queue = deque([(target, 0)])
        seen = {target}
        nodes, frontier = [], []
        while queue:
            name, distance = queue.popleft()
            if distance > depth or len(nodes) == limit:
                frontier.append({"id": name, "reason": "depth" if distance > depth else "limit"})
                continue
            binding = self._bindings[name]
            ports = {}
            for port, read in binding.reads.items():
                ports[port] = {"source": read.id, "type": self._bindings[read.id].type}
                if read.id not in seen:
                    seen.add(read.id)
                    queue.append((read.id, distance + 1))
            nodes.append({"id": name, "type": binding.type, "expression": binding.expression, "ports": ports})
        return {"root": target, "scope": [], "nodes": nodes, "frontier": frontier}

    def apply(self, change: dict) -> str:
        """Replace one observed name read with a visible, type-compatible binding."""
        if (not isinstance(change, dict) or set(change) != {"target", "port", "before", "after"}
                or any(not isinstance(value, str) for value in change.values())):
            raise ValueError("Expected target, port, before and after strings")
        name, port = change["target"], change["port"]
        binding = self._bindings.get(name)
        if binding is None or port not in binding.reads:
            raise ValueError(f"No editable name read at {name!r}, port {port!r}")
        read = binding.reads[port]
        if read.id != change["before"]:
            raise ValueError(f"Guard mismatch: found {read.id!r} at {name!r}, port {port!r}")
        after = change["after"]
        if not after.isidentifier() or keyword.iskeyword(after):
            raise ValueError(f"Expected a Python identifier, got {after!r}")
        replacement = self._bindings.get(after)
        if replacement is None or replacement.order >= binding.order:
            raise ValueError(f"Replacement {after!r} is not defined before {name!r}")
        if replacement.type != self._bindings[read.id].type:
            raise ValueError("Replacement type differs from the original name")
        start, end = self._span(read)
        return (self._source[:start] + after.encode("utf-8") + self._source[end:]).decode("utf-8")
