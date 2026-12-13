#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Classify shader normalization sites from the compiled SPIR-V def-use slice of each load."""

from __future__ import annotations

import collections
import re
import subprocess  # nosec B404 - TimeoutExpired type only, no process started here.
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.sweep_vulkan_features import (  # noqa: E402
    GLSLANG,
    GLSLANG_ARGS,
    MAX_TOOL_BYTES,
    SPIRV_DIS,
    SPIRV_OPT,
    SPIRV_VAL,
    VulkanFeatureSweepError,
    require_tool,
    run_tool,
)
from scripts.variant_sweep import check_deadline, mask_literals  # noqa: E402

MAX_INSTR = 2000000
MAX_STEPS = 5000000
MAX_ROOT = 64
DEADLINE_STRIDE = 65536
MAX_DIAGNOSTIC_CHARS = 160
CLIP_CALL = re.compile(r"\b(?:av_clip|CLIP)\w*\s*\(", re.ASCII)
CLIP_REASON = "clip has no SPIR-V form after inlining"
KINDS = ("clamp", "shift", "mask")
CLAMPS = ("UClamp", "SClamp", "FClamp", "NClamp")
SHIFTS = ("OpShiftRightLogical", "OpShiftRightArithmetic")
LOADS = ("OpImageRead", "OpImageFetch")
CMPXCHG = ("OpAtomicCompareExchange", "OpAtomicCompareExchangeWeak")
CONSTS = ("OpConstant", "OpConstantComposite")
PTR_OPS = ("OpAccessChain", "OpInBoundsAccessChain", "OpPtrAccessChain", "OpInBoundsPtrAccessChain")
SINK_SC = ("Output", "StorageBuffer", "PhysicalStorageBuffer", "Workgroup")
VAR_SC = ("Function", "Private")
NOFLOW = ("OpLabel", "OpVariable", "OpString", "OpExtInstImport")
UNTYPED = ("OpLabel", "OpString", "OpExtInstImport")
STR_RE = re.compile(r'"(?:[^"\\]|\\.)*"', re.S)
LONE_CR = re.compile(r"\r(?!\n)")
GLSLANG_BASE = GLSLANG_ARGS[:-2]
# Pass list, in order:
# 1 merge-return, inline-entry-points-exhaustive and eliminate-dead-functions: inline every call
#   so the slice follows values across function boundaries.
#   merge-return runs right before the inliner as in the spirv-opt -O recipe, so functions
#   with several returns inline.
# 2 convert-local-access-chains: constant-index access chains become whole-vector loads and
#   stores so SSA can promote them.
#   eliminate-dead-code-aggressive: drops the dead access chains that would pin the variable.
#   ssa-rewrite: lift Function variables to SSA values, so a store then a load is one def-use
#   edge; a variable that survives is reported as an explicit unknown.
# 3 eliminate-dead-code-aggressive then eliminate-dead-branches: fold constant selectors of
#   branches and switches and drop the code they made unreachable.
# 4 ccp then eliminate-dead-branches and eliminate-dead-code-aggressive: propagate constants
#   so a constant-false loop back-edge folds and the loop body is visited once.
#   simplify-instructions (right after ccp): folds an extract of an insert to the inserted lane.
OPT_PASSES = (
    "--merge-return",
    "--inline-entry-points-exhaustive",
    "--eliminate-dead-functions",
    "--convert-local-access-chains",
    "--eliminate-dead-code-aggressive",
    "--ssa-rewrite",
    "--eliminate-dead-code-aggressive",
    "--eliminate-dead-branches",
    "--eliminate-dead-code-aggressive",
    "--ccp",
    "--simplify-instructions",
    "--eliminate-dead-branches",
    "--eliminate-dead-code-aggressive",
)
TOOLS = (GLSLANG, SPIRV_OPT, SPIRV_VAL, SPIRV_DIS)


class SliceState(NamedTuple):
    """One shader verdict: state is site, none or unknown; detail is path:line or the reason."""

    state: str
    detail: str


class Analysis(NamedTuple):
    """A verdict with the per-class counts and the tool steps as the module saw them."""

    state: SliceState
    classes: str
    compile_rc: str
    opt_rc: str
    val_rc: str


class LimitExceeded(Exception):
    """Raised when an analysis limit is hit; the shader is unknown, never partly classified."""

    def __init__(self, reason: str) -> None:
        """Record the reason naming the limit and its value."""
        super().__init__(reason)
        self.reason = reason


class ToolFailure(Exception):
    """Raised when one compile, optimise, validate or disassemble step fails on one shader."""

    def __init__(self, step: str, tool: str, detail: str) -> None:
        """Record the failed step (compile, opt, val, dis), the tool name and its first line."""
        super().__init__(f"{tool} failed: {detail}")
        self.step = step
        self.tool = tool
        self.detail = detail


class Inst:
    """One disassembled instruction with its current source line."""

    __slots__ = ("args", "fn", "line", "op", "res")

    def __init__(self, res: str | None, op: str, args: list[str], line: int | None) -> None:
        """Store result id, opcode, raw operand tokens and line."""
        self.res = res
        self.op = op
        self.args = args
        self.line = line
        self.fn: str | None = None


def ops(ins: Inst) -> list[str]:
    """Return operands without the result type token."""
    if ins.res is None or ins.op.startswith("OpType") or ins.op in UNTYPED:
        return ins.args
    return ins.args[1:]


def split_line(text: str) -> tuple[str | None, str, list[str]]:
    """Split one disassembly line into result id, opcode and operand tokens."""
    toks = STR_RE.sub("STR", text).split()
    if len(toks) >= 3 and toks[1] == "=":
        return toks[0], toks[2], toks[3:]
    return None, toks[0], toks[1:]


def quote_open(text: str, inside: bool) -> bool:
    """Return whether a quoted operand is open after text, given whether it was open before."""
    escaped = False
    for ch in text:
        if escaped:
            escaped = False
        elif inside and ch == "\\":
            escaped = True
        elif ch == '"':
            inside = not inside
    return inside


def records(lines: list[str]) -> list[str]:
    """Join physical lines into instruction records; a quoted operand such as the OpSource
    text of a -g build keeps its newlines, so its lines belong to the record that opened it."""
    out: list[str] = []
    parts: list[str] = []
    inside = False
    for raw in lines:
        if not inside and raw.lstrip().startswith(";"):
            out.append(raw)
            continue
        parts.append(raw)
        inside = quote_open(raw, inside)
        if not inside:
            out.append("\n".join(parts))
            parts = []
    if parts:
        out.append("\n".join(parts))
    return out


def parse(text: str) -> list[Inst]:
    """Parse disassembly text into instructions carrying the current OpLine line."""
    out: list[Inst] = []
    cur: int | None = None
    lines = text.splitlines()
    if len(lines) > MAX_INSTR:
        raise LimitExceeded(f"instruction limit {MAX_INSTR} exceeded")
    for raw in records(lines):
        s = raw.strip()
        if not s or s.startswith(";"):
            continue
        res, op, args = split_line(s)
        if op in ("OpLine", "OpNoLine"):
            cur = int(args[1]) if op == "OpLine" else None
            continue
        out.append(Inst(res, op, args, cur))
        if op == "OpLabel":
            cur = None
    return out


class Module:
    """Def-use indexes over a parsed module."""

    def __init__(self, insts: list[Inst], deadline: float) -> None:
        """Build def, use, pointer-type, pointer-derivation and call-result indexes."""
        self.insts = insts
        self.deadline = deadline
        self.ticks = 0
        self.defs: dict[str, Inst] = {}
        self.ptr_sc: dict[str, str] = {}
        self.uses: dict[str, list[int]] = collections.defaultdict(list)
        self.parent: dict[str, str] = {}
        self.children: dict[str, list[str]] = collections.defaultdict(list)
        self.calls: dict[str, list[str]] = collections.defaultdict(list)
        cur_fn: str | None = None
        for i, ins in enumerate(insts):
            cur_fn = self.index_fn(ins, cur_fn)
            if ins.res is not None:
                self.defs[ins.res] = ins
            if ins.op == "OpTypePointer":
                self.ptr_sc[ins.res or ""] = ins.args[0]
            for tok in ins.args:
                if tok.startswith("%"):
                    self.uses[tok].append(i)
        for ins in insts:
            if ins.op in PTR_OPS or (ins.op == "OpCopyObject" and self.sc_of(ins.res or "")):
                self.parent[ins.res or ""] = ops(ins)[0]
        for res in list(self.parent):
            self.children[self.root(res)].append(res)

    def tick(self) -> None:
        """Count one unit of analysis work on this module; every DEADLINE_STRIDE units, summed
        over all slices and scans, check the shared deadline."""
        self.ticks += 1
        if self.ticks % DEADLINE_STRIDE == 0:
            check_deadline(self.deadline)

    def index_fn(self, ins: Inst, cur_fn: str | None) -> str | None:
        """Record the function of ins and its call result; return the function id after ins."""
        if ins.op == "OpFunction":
            cur_fn = ins.res
        elif ins.op == "OpFunctionCall" and ins.res is not None:
            self.calls[ops(ins)[0]].append(ins.res)
        ins.fn = cur_fn
        return None if ins.op == "OpFunctionEnd" else cur_fn

    def sc_of(self, pid: str) -> str | None:
        """Return the storage class of a pointer id or None."""
        d = self.defs.get(pid)
        if d is None or d.res is None or not d.args:
            return None
        return self.ptr_sc.get(d.args[0])

    def root(self, pid: str) -> str:
        """Follow pointer derivations to the base id; more than MAX_ROOT hops is a limit hit."""
        for _ in range(MAX_ROOT):
            if pid not in self.parent:
                return pid
            pid = self.parent[pid]
        if pid in self.parent:
            raise LimitExceeded(f"pointer chain limit {MAX_ROOT} exceeded")
        return pid


class State:
    """Forward slice state: tainted values, pointers, tracked variables and sink flags."""

    def __init__(self, mod: Module) -> None:
        """Start with empty sets and cleared flags."""
        self.mod = mod
        self.tainted: set[str] = set()
        self.pointers: set[str] = set()
        self.vars: set[str] = set()
        self.work: list[str] = []
        self.data = self.addr = self.var = self.ctrl = self.call = False
        self.other: set[str] = set()
        self.steps = 0

    def taint(self, ident: str) -> None:
        """Add a value id to the slice."""
        if ident not in self.tainted:
            self.tainted.add(ident)
            self.work.append(ident)

    def point(self, ident: str) -> None:
        """Add an address-tainted pointer id."""
        if ident not in self.pointers:
            self.pointers.add(ident)
            self.work.append(ident)

    def track(self, var: str) -> None:
        """Track a variable and revisit its derived pointers."""
        if var not in self.vars:
            self.vars.add(var)
            self.work.append(var)
            self.work.extend(self.mod.children.get(var, ()))


def h_store(st: State, o: list[str], v: str) -> None:
    """Handle an OpStore use of v."""
    if o[1] == v:
        sc = st.mod.sc_of(o[0])
        if sc in SINK_SC:
            st.data = True
        elif sc in VAR_SC:
            st.var = True
            st.track(st.mod.root(o[0]))
        else:
            st.other.add(str(sc))
    if o[0] == v:
        st.addr = True


def h_chain(st: State, ins: Inst, o: list[str], v: str) -> None:
    """Handle an access chain use of v."""
    if v in o[1:]:
        st.addr = True
        st.point(ins.res or "")
    elif o[0] == v and (v in st.pointers or v in st.tainted):
        st.point(ins.res or "")


def h_load(st: State, ins: Inst, o: list[str], v: str) -> None:
    """Handle an OpLoad use of v."""
    if o[0] != v:
        return
    if st.mod.root(v) in st.vars:
        st.taint(ins.res or "")
    elif v in st.pointers or v in st.tainted:
        st.addr = True


def h_atomic(st: State, ins: Inst, o: list[str], v: str) -> None:
    """Handle an atomic use of v: a compare-exchange writes only its Value operand, and its
    Comparator only decides whether that write happens, a control dependence."""
    if o[0] == v:
        st.addr = True
    swap = ins.op in CMPXCHG
    if v in (o[4:5] if swap else o[3:]):
        st.data = True
        if ins.res is not None:
            st.taint(ins.res)
    elif swap and o[5:6] == [v]:
        st.ctrl = True


def h_image_read(st: State, ins: Inst, o: list[str], v: str) -> None:
    """Handle an OpImageRead or OpImageFetch use of v: a coordinate or image operand is an
    address, and only a tainted image makes the texel read from it part of the slice."""
    if v in o[1:]:
        st.addr = True
    if o[0] == v and ins.res is not None:
        st.taint(ins.res)


def h_image_write(st: State, o: list[str], v: str) -> None:
    """Handle an OpImageWrite use of v."""
    st.data = st.data or o[2] == v
    st.addr = st.addr or o[1] == v


def h_return(st: State, ins: Inst) -> None:
    """Handle an OpReturnValue use: the slice continues at every call result of its function."""
    for res in st.mod.calls.get(ins.fn or "", ()):
        st.taint(res)


def h_flow(st: State, ins: Inst) -> None:
    """Handle any other value-producing use: the result joins the slice."""
    if ins.res is not None and ins.op not in NOFLOW:
        st.call = st.call or ins.op == "OpFunctionCall"
        st.taint(ins.res)


def handle(st: State, ins: Inst, v: str) -> None:
    """Dispatch one use of v by opcode."""
    op = ins.op
    o = ops(ins)
    if op == "OpStore":
        h_store(st, o, v)
    elif op == "OpImageWrite":
        h_image_write(st, o, v)
    elif op in LOADS:
        h_image_read(st, ins, o, v)
    elif op.startswith("OpAtomic"):
        h_atomic(st, ins, o, v)
    elif op in PTR_OPS:
        h_chain(st, ins, o, v)
    elif op == "OpLoad":
        h_load(st, ins, o, v)
    elif op in ("OpBranchConditional", "OpSwitch"):
        st.ctrl = st.ctrl or o[0] == v
    elif op == "OpReturnValue":
        h_return(st, ins)
    else:
        h_flow(st, ins)


def propagate(mod: Module, seeds: list[str]) -> State:
    """Run the forward slice from seed ids and return its state."""
    st = State(mod)
    for seed in seeds:
        st.taint(seed)
    while st.work:
        if st.steps >= MAX_STEPS:
            raise LimitExceeded(f"step limit {MAX_STEPS} exceeded")
        st.steps += 1
        mod.tick()
        v = st.work.pop()
        for ii in mod.uses.get(v, ()):
            mod.tick()
            handle(st, mod.insts[ii], v)
    return st


def is_const(mod: Module, ident: str) -> bool:
    """Return True when ident is a scalar or composite constant, such as uvec4(255u)."""
    return ident in mod.defs and mod.defs[ident].op in CONSTS


def norm_key(mod: Module, ins: Inst, kind: str) -> str | None:
    """Return the normalization key of ins for the kind, or None."""
    o = ops(ins)
    if kind == "clamp" and ins.op == "OpExtInst" and len(o) > 2 and o[1] in CLAMPS:
        return "ExtInst:" + o[1]
    if kind == "shift" and ins.op in SHIFTS:
        return ins.op
    if kind == "mask" and ins.op == "OpBitwiseAnd" and len(o) == 2:
        consts = [x for x in o if is_const(mod, x)]
        return ins.op if len(consts) == 1 else None
    return None


def classify(st: State) -> tuple[str, str]:
    """Map slice flags to (class, reason)."""
    early = (
        (st.var, "slice passes surviving Function variable"),
        (st.call, "function call survives inlining"),
    )
    for flag, why in early:
        if flag:
            return "unknown", why
    if st.data or st.addr:
        return ("contributing" if st.data else "address-only"), ""
    late = (
        (st.ctrl, "control-dependent only"),
        (bool(st.other), "store to storage class " + ",".join(sorted(st.other))),
    )
    for flag, why in late:
        if flag:
            return "unknown", why
    return "unknown", "no sink reached"


def value_operands(mod: Module, ins: Inst, kind: str) -> list[str]:
    """Return the value operand ids of a normalization: clamp x, shift Base, non-constant mask."""
    o = ops(ins)
    if kind == "clamp":
        return [o[2]]
    if kind == "shift":
        return [o[0]]
    return [x for x in o if not is_const(mod, x)]


def holds(mod: Module, norm: Inst, kind: str, sl: set[str]) -> bool:
    """Return True when a value operand of the normalization lies in the load slice sl."""
    return any(x in sl for x in value_operands(mod, norm, kind))


def holders_of(
    mod: Module, norm: Inst, kind: str, slices: list[tuple[Inst, set[str]]]
) -> list[Inst]:
    """Return the loads whose slice holds a value operand of norm; each check is one tick."""
    out = []
    for ld, sl in slices:
        mod.tick()
        if holds(mod, norm, kind, sl):
            out.append(ld)
    return out


def load_slices(mod: Module) -> list[tuple[Inst, set[str]]]:
    """Return (load, slice set) for every load in the module."""
    out = []
    for ins in mod.insts:
        if ins.op in LOADS and ins.res is not None:
            out.append((ins, propagate(mod, [ins.res]).tainted))
    return out


def norm_list(mod: Module, kind: str) -> list[Inst]:
    """Return normalization instructions of the kind in the module."""
    return [i for i in mod.insts if norm_key(mod, i, kind) is not None]


def discarded_count(
    raw: Module, can: Module, kind: str, rslices: list[tuple[Inst, set[str]]]
) -> int:
    """Count raw-slice normalizations absent from canonical, matched by opcode and line."""
    rc: collections.Counter = collections.Counter()
    for n in norm_list(raw, kind):
        if n.line is not None and holders_of(raw, n, kind, rslices):
            rc[(norm_key(raw, n, kind), n.line)] += 1
    cc = collections.Counter((norm_key(can, n, kind), n.line) for n in norm_list(can, kind))
    return sum(max(0, c - cc[k]) for k, c in rc.items())


class Tally:
    """Per-kind result: class counts, unknown reasons and contributing load lines."""

    def __init__(self) -> None:
        """Start empty."""
        self.counts: collections.Counter = collections.Counter()
        self.unknown: set[str] = set()
        self.loads: list[int] = []

    def add(self, cls: str, why: str) -> None:
        """Record one classified normalization."""
        self.counts[cls] += 1
        if why:
            self.unknown.add(why)


def classify_one(can: Module, norm: Inst, holders: list[Inst], tally: Tally) -> None:
    """Classify one canonical normalization reached by at least one load slice."""
    if norm.line is None:
        tally.add("unknown", "no OpLine before the instruction")
        return
    cls, why = classify(propagate(can, [norm.res or ""]))
    tally.add(cls, why)
    lines = [ld.line for ld in holders if ld.line is not None]
    if cls != "contributing":
        return
    if lines:
        tally.loads.append(min(lines))
    else:
        tally.unknown.add("no OpLine before load")


def classify_kind(raw: Module, can: Module, kind: str) -> Tally:
    """Classify every normalization of the kind that a load slice reaches."""
    tally = Tally()
    slices = load_slices(can)
    for norm in norm_list(can, kind):
        holders = holders_of(can, norm, kind, slices)
        if holders:
            classify_one(can, norm, holders, tally)
    discarded = discarded_count(raw, can, kind, load_slices(raw))
    if discarded:
        tally.counts["discarded"] += discarded
    return tally


def first_line(text: str, scrub: tuple[tuple[str, str], ...] = ()) -> str:
    """Return the first error line, else the first non-empty line, scrubbed, table-safe, bounded."""
    for old, new in scrub:
        text = text.replace(old, new)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    errors = [line for line in lines if line.lower().startswith("error")]
    chosen = (errors or lines or ["no diagnostic"])[0]
    return chosen.replace("|", "/")[:MAX_DIAGNOSTIC_CHARS]


def run_step(
    step: str,
    tool: Path,
    args: list[str],
    deadline: float,
    scrub: tuple[tuple[str, str], ...] = (),
) -> str:
    """Run one tool through run_tool; a missing tool raises, any other failure is ToolFailure."""
    require_tool(str(tool))
    try:
        return run_tool([str(tool), *args], deadline, MAX_TOOL_BYTES, tool.name)
    except VulkanFeatureSweepError as exc:
        detail = str(exc).partition(" failed:")[2] or str(exc)
        raise ToolFailure(step, tool.name, first_line(detail, scrub)) from exc
    except subprocess.TimeoutExpired as exc:
        # The per-tool cap ran out; an exhausted shared deadline still stops the sweep.
        check_deadline(deadline)
        raise ToolFailure(step, tool.name, f"timed out after {exc.timeout:g} s") from exc
    except RuntimeError as exc:
        # run_tool raises RuntimeError for the shared deadline (stop) and the output cap (unknown).
        check_deadline(deadline)
        raise ToolFailure(step, tool.name, first_line(str(exc), scrub)) from exc


def build(source: str, stage: str, deadline: float, name: str) -> tuple[str, str]:
    """Compile, optimise, validate, disassemble; a failed step names the shader, not temp paths."""
    text = LONE_CR.sub("\n", source)
    with tempfile.TemporaryDirectory(prefix="spv_") as tmp:
        src, raw_spv, can_spv = (Path(tmp) / leaf for leaf in ("in.glsl", "raw.spv", "can.spv"))
        src.write_bytes(text.encode("utf-8"))
        scrub = ((str(src), name), (f"{tmp}/", ""), (tmp, ""))
        glslang = [*GLSLANG_BASE, "-S", stage, "-g", "-o", str(raw_spv), str(src)]
        run_step("compile", GLSLANG, glslang, deadline, scrub)
        opt = [*OPT_PASSES, str(raw_spv), "-o", str(can_spv)]
        run_step("opt", SPIRV_OPT, opt, deadline, scrub)
        run_step("val", SPIRV_VAL, [str(can_spv)], deadline, scrub)
        raw = run_step("dis", SPIRV_DIS, ["--raw-id", str(raw_spv)], deadline, scrub)
        can = run_step("dis", SPIRV_DIS, ["--raw-id", str(can_spv)], deadline, scrub)
    return raw, can


def rcs_for(failed: str | None) -> tuple[str, str, str]:
    """Return (compile, opt, val) rc cells: 0 done, 1 failed, na not run."""
    order = ("compile", "opt", "val")
    if failed is None or failed == "dis":
        return "0", "0", "0"
    cells = ["0" if order.index(s) < order.index(failed) else "na" for s in order]
    cells[order.index(failed)] = "1"
    return cells[0], cells[1], cells[2]


def verdict(shader_path: str, tally: Tally) -> SliceState:
    """Turn a tally into site, unknown or none; a contributing load beats any unknown."""
    if tally.loads:
        return SliceState("site", f"{shader_path}:{min(tally.loads)}")
    if tally.unknown:
        return SliceState("unknown", ";".join(sorted(tally.unknown)))
    return SliceState("none", "")


def clip_state(source: str) -> SliceState:
    """Return none without a clip call token in the comment-stripped source, else unknown."""
    if CLIP_CALL.search(mask_literals(source)) is None:
        return SliceState("none", "")
    return SliceState("unknown", CLIP_REASON)


def analyse_shader(
    shader_path: str, source: str, kind: str, stage: str, deadline: float
) -> Analysis:
    """Analyse one shader for one normalization kind and return the verdict with its detail."""
    if kind == "clip":
        return Analysis(clip_state(source), "", "na", "na", "na")
    if kind not in KINDS:
        return Analysis(SliceState("none", ""), "", "na", "na", "na")
    for tool in TOOLS:
        require_tool(str(tool))
    try:
        raw, can = build(source, stage, deadline, shader_path)
    except ToolFailure as exc:
        reason = f"{exc.tool} failed: {exc.detail}"
        return Analysis(SliceState("unknown", reason), "", *rcs_for(exc.step))
    try:
        tally = classify_kind(Module(parse(raw), deadline), Module(parse(can), deadline), kind)
    except LimitExceeded as exc:
        return Analysis(SliceState("unknown", exc.reason), "", "0", "0", "0")
    classes = ",".join(f"{k}:{tally.counts[k]}" for k in sorted(tally.counts))
    return Analysis(verdict(shader_path, tally), classes, "0", "0", "0")


def slice_state(
    shader_path: str, source: str, kind: str, stage: str, deadline: float
) -> SliceState:
    """Return site (path:line), none or unknown (reason) for one shader and kind."""
    return analyse_shader(shader_path, source, kind, stage, deadline).state
