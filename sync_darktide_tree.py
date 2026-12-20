"""Sync Darktide *_tree.lua layouts into local talent-simulator presets.

Writes strictly to a local output directory (default: ./dist) and ./state,
and never touches your web root. Supports:
  - Exact centered coordinates & edges from Aussiemon/Darktide-Source-Code
  - Sandboxed Lua extraction from Darktide_Enhanced_Descriptions_BETA
  - Icon, resolved tooltip, base stats & mechanics import from kuli's Steam guides
  - Node-order preservation so shared build codes stay valid across patches
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import urllib.request
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

CELL_W = 114.0
CELL_H = 106.0
COORD_SCALE = 1.05

LUA_TYPE_MAP: dict[str, str] = {
    "start": "hub",
    "ability": "ability",
    "ability_choice": "act",
    "tactical": "blitz",
    "aura": "aura",
    "ability_modifier": "subnode",
    "ability_choice_modifier": "subnode",
    "tactical_modifier": "subnode",
    "aura_modifier": "subnode",
    "keystone": "keystone",
    "keystone_modifier": "keystone_mod",
    "stat": "stat",
    "default": "talent",
}

# Darktide *_tree.lua stores top-left widget coordinates; add half-size for true centers
LUA_NODE_SIZE: dict[str, float] = {
    "start": 120.0,
    "ability": 132.0,
    "ability_choice": 132.0,
    "tactical": 110.0,
    "aura": 110.0,
    "keystone": 110.0,
    "stat": 82.0,
    "default": 80.0,
    "ability_modifier": 80.0,
    "ability_choice_modifier": 80.0,
    "tactical_modifier": 80.0,
    "aura_modifier": 80.0,
    "keystone_modifier": 80.0,
}

MODIFIER_PARENT_TYPES: dict[str, set[str]] = {
    "ability_choice_modifier": {"ability_choice"},
    "ability_modifier": {"ability", "ability_choice"},
    "tactical_modifier": {"tactical"},
    "aura_modifier": {"aura"},
    "keystone_modifier": {"keystone"},
}

ARCHETYPE_DISPLAY_NAMES: dict[str, str] = {
    "adamant": "Arbitrator",
    "arbites": "Arbitrator",
    "broker": "Hive Scum",
    "scum": "Hive Scum",
    "cryptic": "Skitarius",
    "skitarius": "Skitarius",
    "skitarii": "Skitarius",
    "dauntless": "Sister Novitiate",
    "ogryn": "Ogryn",
    "psyker": "Psyker",
    "veteran": "Veteran",
    "zealot": "Zealot",
}

ARCHETYPE_TO_ED_MODULE: dict[str, str] = {
    "psyker": "TALENTS_Psyker.lua",
    "veteran": "TALENTS_Veteran.lua",
    "zealot": "TALENTS_Zealot.lua",
    "ogryn": "TALENTS_Ogryn.lua",
    "adamant": "TALENTS_Arbites.lua",
    "arbites": "TALENTS_Arbites.lua",
    "broker": "TALENTS_Scum.lua",
    "scum": "TALENTS_Scum.lua",
    "cryptic": "TALENTS_Skitarii.lua",
    "skitarius": "TALENTS_Skitarii.lua",
    "skitarii": "TALENTS_Skitarii.lua",
    "dauntless": "TALENTS_Dauntless.lua",
}

KULI_GUIDE_IDS: dict[str, str] = {
    "adamant": "3472722314",
    "arbites": "3472722314",
    "broker": "3586590987",
    "scum": "3586590987",
    "cryptic": "3674757853",
    "ogryn": "3094034467",
    "psyker": "3094028505",
    "skitarius": "3674757853",
    "skitarii": "3674757853",
    "veteran": "3094038976",
    "zealot": "3088553235",
    "dauntless": "3822266664",
}

# Internal talent ID -> exact English name for nodes absent from Enhanced Descriptions
TALENT_NAME_OVERRIDES: dict[str, str] = {
    # Psyker
    "psyker_2_tier_3_name_2": "Psykinetic's Aura",
    "psyker_venting_improvements": "Mind in Motion",
    "psyker_increased_warp_damage": "Focused Warp",
    "psyker_increased_blitz_damage": "Psykinetic Grip",
    "psyker_weapon_attacks_peril_equilibrium": "Peril Equilibrium",
    # Veteran
    "veteran_dodging_grants_stamina": "Duck and Dive",
    "veteran_snipers_focus_rending_bonus": "Crack in their Armour",
    # Hive Scum (broker)
    "base_toxin_power_boost_1": "Potent Tox",
    # Ogryn
    "ogryn_free_reload_after_ability": "Found Some More",
    # Skitarius (cryptic)
    "cryptic_grenade_ability_arc_grenade": "Arc Grenades",
    "cryptic_discharge_attack_speed_increase": "Voltaic Motivator",
    "cryptic_force_field_capacitance_restore": "Kinetic Repulsion",
    # Zealot
    "zealot_bolstering_prayer": "Chorus of Spiritual Fortitude",
    "zealot_channel_grants_toughness_damage_reduction": "Holy Cause",
    "zealot_channel_grants_damage": "Ecclesiarch's Call",
    "zealot_toughness_while_shooting": "The Voice of Terra",
    "zealot_reduced_damage_from_ranged": "Wait in Line",
    "zealot_weapon_special_damage": "Holy Tools",
    "zealot_melee_kills_restore_toughness_to_target": "Got Your Back",
    "zealot_reload_from_melee": "Out of Pocket",
    "zealot_dmg_vs_burning_electrocuted": "Purifying Hatred",
    "zealot_attack_speed": "Faithful Frenzy",
    "zealot_resist_death_ability": "Zealous Pilgrim",
    "zealot_resist_death_golden_toughness": "Risen",
}

TOKEN_RE = re.compile(
    r"""
    (?P<WS>\s+)
    |(?P<BCOMMENT>--\[\[[\s\S]*?\]\])
    |(?P<COMMENT>--[^\n]*)
    |(?P<STRING>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')
    |(?P<NUMBER>-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
    |(?P<IDENT>[A-Za-z_][A-Za-z0-9_]*)
    |(?P<SYMBOL>[{}\[\]=,;])
    """,
    re.VERBOSE,
)

COLOR_TAG_RE = re.compile(r"\{#[^}]*\}")

# Trusted outer Lua wrapper: pre-reads ONLY explicitly whitelisted mod files,
# then executes them inside a stripped sandbox (no io, os, package, debug, dofile).
LUA_SANDBOX_HARNESS = r"""
local function json_escape(s)
  return (s:gsub('[%c\\"]', function(c)
    local map = {
      ['\\'] = '\\\\', ['"'] = '\\"', ['\b'] = '\\b',
      ['\f'] = '\\f', ['\n'] = '\\n', ['\r'] = '\\r', ['\t'] = '\\t'
    }
    return map[c] or string.format('\\u%04x', c:byte())
  end))
end

local function load_sandboxed(src, name, env)
  if src:sub(1, 1) == "\27" then
    return nil, "bytecode rejected"
  end
  if setfenv then
    local fn, err = loadstring(src, name)
    if not fn then return nil, err end
    setfenv(fn, env)
    return fn
  else
    return load(src, name, "t", env)
  end
end

-- Pre-read whitelisted files before entering sandbox
local preloaded = {}
local ordered = {}
for i = 1, #arg do
  local role, rel, abs = arg[i]:match("^([^|]+)|([^|]+)|(.+)$")
  if role and abs then
    local f = io.open(abs, "rb")
    if f then
      local content = f:read("*a")
      f:close()
      preloaded[rel] = content
      preloaded[rel:gsub("%.lua$", "")] = content
      table.insert(ordered, { role = role, rel = rel, content = content })
    end
  end
end

local phrase_map = {}
local results = {}

local function harvest_strings(tbl, depth)
  if type(tbl) ~= "table" or depth > 4 then return end
  for k, v in pairs(tbl) do
    if type(k) == "string" and type(v) == "string" and v ~= "" then
      if not phrase_map[k] then phrase_map[k] = v end
    elseif type(v) == "table" then
      harvest_strings(v, depth + 1)
    end
  end
end

local function is_english(locales)
  if type(locales) ~= "table" then return true end
  for _, loc in ipairs(locales) do
    if loc == "en" then return true end
  end
  return false
end

local function make_dummy_color_mt()
  return {
    __index = function()
      return function() return { 255, 255, 255, 255 } end
    end
  }
end

local Utils = {
  DOT_NC = "•",
  DOT_RED = "•",
  DOT_GREEN = "•",
  CKWord = function(text) return tostring(text or "") end,
  CNumb = function(text) return tostring(text or "") end,
  CPhrs = function(k) return phrase_map[k] or "" end,
  CNote = function(k) return phrase_map[k] or "" end,
  loc_text = function(t) return function() return tostring(t or "") end end,
  create_template = function(id, loc_keys, locales, handle_func)
    if is_english(locales) and type(loc_keys) == "table" and type(handle_func) == "function" then
      local ok, val = pcall(handle_func, "en", "")
      if ok and type(val) == "string" and val ~= "" then
        for _, k in ipairs(loc_keys) do
          if type(k) == "string" then results[k] = val end
        end
      end
    end
    return { id = id, loc_keys = loc_keys, locales = locales, handle_func = handle_func }
  end,
}
setmetatable(Utils, {
  __index = function()
    return function(a) return tostring(a or "") end
  end
})

local sandbox_env
local mock_mod = {
  get_utils = function() return Utils end,
  get = function(_, _) return "white" end,
  localize = function(_, k) return tostring(k or "") end,
  info = function() end,
  warning = function() end,
  error = function() end,
  echo = function() end,
  add_global_localize_strings = function(_, tbl)
    if type(tbl) == "table" then
      for k, v in pairs(tbl) do
        if type(k) == "string" and type(v) == "table" and type(v.en) == "string" then
          results[k] = v.en
        end
      end
    end
  end,
  io_dofile = function(_, rel)
    local src = preloaded[rel] or preloaded[rel .. ".lua"]
    if not src then return {} end
    local fn, err = load_sandboxed(src, "@" .. rel, sandbox_env)
    if not fn then return {} end
    local ok, res = pcall(fn)
    return ok and res or {}
  end,
}
setmetatable(mock_mod, { __index = function() return function() end end })

sandbox_env = {
  pairs = pairs,
  ipairs = ipairs,
  next = next,
  type = type,
  tostring = tostring,
  tonumber = tonumber,
  select = select,
  pcall = pcall,
  xpcall = xpcall,
  error = error,
  assert = assert,
  setmetatable = setmetatable,
  getmetatable = getmetatable,
  unpack = table.unpack or unpack,
  string = string,
  table = table,
  math = math,
  get_mod = function() return mock_mod end,
  Localize = function(k) return tostring(k or "") end,
  Color = setmetatable({}, make_dummy_color_mt()),
  InputUtils = { apply_color_to_input_text = function(t) return tostring(t or "") end },
  Managers = {},
  Application = { user_setting = function() return "en" end },
}
sandbox_env._G = sandbox_env

for _, item in ipairs(ordered) do
  local fn, err = load_sandboxed(item.content, "@" .. item.rel, sandbox_env)
  if fn then
    local ok, res = pcall(fn)
    if ok and type(res) == "table" then
      if item.role == "kwords" then
        harvest_strings(res, 0)
      else
        for k, v in pairs(res) do
          if type(k) == "string" and type(v) == "table" and type(v.en) == "string" then
            results[k] = v.en
          end
        end
      end
    end
  end
end

-- Emit JSON object to stdout
io.write("{")
local first = true
for k, v in pairs(results) do
  if not first then io.write(",") end
  first = false
  io.write('"' .. json_escape(k) .. '":"' .. json_escape(v) .. '"')
end
io.write("}\n")
"""


def parse_lua_table(text: str) -> Any:
    """Parse static Lua return tables (Darktide *_tree.lua layout files)."""
    tokens = [
        (m.lastgroup, m.group())
        for m in TOKEN_RE.finditer(text)
        if m.lastgroup not in ("WS", "COMMENT", "BCOMMENT")
    ]
    pos = 0

    def peek(offset: int = 0) -> tuple[str | None, str]:
        idx = pos + offset
        return tokens[idx] if idx < len(tokens) else (None, "")

    def consume() -> tuple[str | None, str]:
        nonlocal pos
        tok = tokens[pos]
        pos += 1
        return tok

    def parse_value() -> Any:
        kind, val = peek()
        if kind == "SYMBOL" and val == "{":
            return parse_table()
        if kind == "STRING":
            consume()
            return bytes(val[1:-1], "utf-8").decode("unicode_escape")
        if kind == "NUMBER":
            consume()
            return float(val) if ("." in val or "e" in val.lower()) else int(val)
        if kind == "IDENT":
            consume()
            if val == "true":
                return True
            if val == "false":
                return False
            if val == "nil":
                return None
            return val
        raise ValueError(f"Unexpected Lua token at {pos}: {(kind, val)}")

    def parse_table() -> dict[str, Any] | list[Any]:
        consume()  # '{'
        as_dict: dict[str, Any] = {}
        as_list: list[Any] = []
        while True:
            kind, val = peek()
            if kind == "SYMBOL" and val == "}":
                consume()
                break
            if kind == "IDENT" and peek(1) == ("SYMBOL", "="):
                key = consume()[1]
                consume()  # '='
                as_dict[key] = parse_value()
            elif kind == "SYMBOL" and val == "[":
                consume()  # '['
                key = str(parse_value())
                if peek() == ("SYMBOL", "]"):
                    consume()
                if peek() == ("SYMBOL", "="):
                    consume()
                as_dict[key] = parse_value()
            else:
                as_list.append(parse_value())
            if peek()[0] == "SYMBOL" and peek()[1] in (",", ";"):
                consume()
        return as_dict if as_dict else as_list

    if peek() == ("IDENT", "return"):
        consume()
    return parse_value()


def parse_talents_metadata(talents_files: list[Path]) -> dict[str, dict[str, Any]]:
    """Extract display_name, description loc keys, and simple format_values from *_talents.lua."""
    out: dict[str, dict[str, Any]] = {}
    for tf in talents_files:
        if not tf.exists():
            continue
        text = tf.read_text(encoding="utf-8")

        # Detect whether talent entries are indented 1 tab (dauntless) or 2 tabs (psyker/base classes)
        m_start = re.search(
            r"^([ \t]*)(?:[A-Za-z0-9_]+\.)?talents\s*=\s*\{\s*$", text, re.MULTILINE
        )
        if m_start:
            entry_indent = m_start.group(1) + "\t"
            search_text = text[m_start.end() :]
        else:
            entry_indent = "\t"
            search_text = text

        field_indent = entry_indent + "\t"
        fv_indent = field_indent + "\t"

        entry_re = re.compile(rf"\n{re.escape(entry_indent)}([A-Za-z0-9_]+)\s*=\s*\{{")
        fv_block_re = re.compile(
            rf"format_values\s*=\s*\{{([\s\S]*?)\n{re.escape(field_indent)}\}},"
        )
        fv_item_re = re.compile(
            rf"{re.escape(fv_indent)}([A-Za-z0-9_]+)\s*=\s*\{{([\s\S]*?)\n{re.escape(fv_indent)}\}},"
        )

        blocks = entry_re.split("\n" + search_text)
        for i in range(1, len(blocks) - 1, 2):
            tid = blocks[i]
            body = blocks[i + 1]
            entry: dict[str, Any] = {"format_values": {}}
            if m := re.search(r'display_name\s*=\s*"([^"]+)"', body):
                entry["display_name"] = m.group(1)
            if m := re.search(r'description\s*=\s*"([^"]+)"', body):
                entry["description"] = m.group(1)

            if fv_m := fv_block_re.search(body):
                for fm in fv_item_re.finditer(fv_m.group(1)):
                    fkey, fbody = fm.group(1), fm.group(2)
                    finfo: dict[str, str] = {}
                    if tm := re.search(r'format_type\s*=\s*"([^"]+)"', fbody):
                        finfo["format_type"] = tm.group(1)
                    if pm := re.search(r'prefix\s*=\s*"([^"]+)"', fbody):
                        finfo["prefix"] = pm.group(1)
                    if vm := re.search(r"value\s*=\s*([^\n,]+)", fbody):
                        finfo["value"] = vm.group(1).strip()
                    if finfo:
                        entry["format_values"][fkey] = finfo
            out[tid] = entry

    print(
        f"Parsed {len(out)} talent definitions from {len(talents_files)} Lua file(s)."
    )
    return out


def extract_numeric_settings(settings_lua: Path) -> dict[str, int | float]:
    """Extract flat dotted key -> number pairs from talent_settings_*.lua."""
    text = settings_lua.read_text(encoding="utf-8")
    values: dict[str, int | float] = {}
    stack: list[str] = []

    for raw_line in text.splitlines():
        line = re.sub(r"--.*$", "", raw_line).strip()
        if not line:
            continue
        if m := re.match(r"^(?:local\s+)?([A-Za-z0-9_]+)\s*=\s*\{\s*$", line):
            stack.append(m.group(1))
            continue
        if line.startswith("}"):
            if stack:
                stack.pop()
            continue
        if m := re.match(r"^([A-Za-z0-9_]+)\s*=\s*(-?\d+(?:\.\d+)?)\s*,?\s*$", line):
            key, num_str = m.group(1), m.group(2)
            num: int | float = float(num_str) if "." in num_str else int(num_str)
            values[".".join(stack + [key])] = num

    return values


def resolve_placeholders(
    text: str,
    talent_meta: dict[str, Any],
    settings_nums: dict[str, int | float],
    archetype: str,
) -> str:
    """Resolve simple {var:%s} placeholders using format_values + talent_settings."""
    if "{" not in text or not talent_meta:
        return text
    fvals = talent_meta.get("format_values") or {}
    if not fvals:
        return text

    suffix_map: dict[str, int | float] = {}
    arch_prefix_re = re.compile(rf"^talent_settings\.{re.escape(archetype)}(?:_\d+)?\.")
    for k, v in settings_nums.items():
        suffix_map[k] = v
        stripped = arch_prefix_re.sub("", k)
        if stripped != k:
            suffix_map[stripped] = v

    def repl(match: re.Match[str]) -> str:
        var = match.group(1)
        info = fvals.get(var)
        if not info or "value" not in info:
            return match.group(0)
        raw_val = info["value"]
        num: float | int | None = None
        if re.fullmatch(r"-?\d+(?:\.\d+)?", raw_val):
            num = float(raw_val) if "." in raw_val else int(raw_val)
        elif m_ts := re.match(r"^talent_settings(?:_\d+)?\.(.+)$", raw_val):
            num = suffix_map.get(m_ts.group(1))
        if num is None:
            return match.group(0)

        ftype = info.get("format_type", "number")
        pfx = info.get("prefix", "")
        if ftype == "percentage":
            pct = round(float(num) * 100, 2)
            num_str = f"{int(pct)}" if pct == int(pct) else f"{pct:g}"
            return f"{pfx}{num_str}%"
        num_str = f"{int(num)}" if float(num) == int(num) else f"{float(num):g}"
        return f"{pfx}{num_str}"

    return re.sub(r"\{([A-Za-z0-9_]+):[^}]+\}", repl, text)


def load_enhanced_descriptions(
    ed_repo: Path, archetype: str
) -> tuple[dict[str, str], dict[str, str]]:
    """Run sandboxed Lua to extract English strings + comment titles from Enhanced Descriptions."""
    base = ed_repo / "Enhanced_descriptions"
    if not base.exists():
        base = ed_repo

    lua_bin = shutil.which("lua") or shutil.which("luajit")
    if not lua_bin:
        raise RuntimeError(
            "Neither 'lua' nor 'luajit' found in PATH; required for --enhanced-desc."
        )

    kwords = base / "Colors_Keywords_Numbers/COLORS_KWords.lua"
    numbers = base / "Colors_Keywords_Numbers/COLORS_Numbers.lua"
    names_file = base / "Main_Modules/NAMES_Talents_Blessings.lua"
    mod_name = ARCHETYPE_TO_ED_MODULE.get(archetype, f"TALENTS_{archetype.title()}.lua")
    class_file = base / "Main_Modules/TALENTS" / mod_name

    file_args: list[str] = []
    for role, path in (
        ("kwords", kwords),
        ("kwords", numbers),
        ("names", names_file),
        ("talents", class_file),
    ):
        if path.exists():
            rel = path.relative_to(base.parent).as_posix()
            file_args.append(f"{role}|{rel}|{path.resolve()}")

    if not file_args:
        return {}, {}

    proc = subprocess.run(
        [lua_bin, "-", *file_args],
        input=LUA_SANDBOX_HARNESS,
        text=True,
        capture_output=True,
        timeout=15,
        check=True,
    )
    loc_strings: dict[str, str] = json.loads(proc.stdout)

    # Also harvest English talent names from `--[+ CATEGORY - Talent Name +]--` comments
    comment_names: dict[str, str] = {}
    if class_file.exists():
        pending_title: str | None = None
        for line in class_file.read_text(
            encoding="utf-8", errors="replace"
        ).splitlines():
            cm = re.search(r"--\[\+\s*(.+?)\s*\+\]--", line)
            if cm:
                parts = [p.strip() for p in cm.group(1).split(" - ") if p.strip()]
                eng_parts = [
                    p
                    for p in parts[1:]
                    if not re.search(r"[А-Яа-яЁё]", p) and not p.isdigit()
                ]
                if eng_parts:
                    pending_title = eng_parts[-1]
                continue
            km = re.search(r'\["(loc_[^"]+)"\]\s*=', line)
            if km and pending_title:
                comment_names[km.group(1)] = pending_title
                pending_title = None

    return loc_strings, comment_names


def normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower())


class KuliGuideParser(HTMLParser):
    """Parse kuli's Darktide Steam Community talent guides (names, tooltips, notes, icons, base stats)."""

    def __init__(self) -> None:
        super().__init__()
        self.div_classes: list[set[str]] = []
        self.in_section_title = False
        self.section_title_buf: list[str] = []
        self.current_section = ""

        self.table_depth = 0
        self.pending_h1: str | None = None
        self.table_parent: str | None = None
        self.in_outer_h1 = False
        self.outer_h1_buf: list[str] = []

        self.in_row = False
        self.cell_idx = 0
        self.row_img: str | None = None
        self.row_heading: str | None = None
        self.row_heading_tag = ""
        self.row_quote: list[str] = []
        self.row_notes: list[str] = []
        self.row_cells: list[list[str]] = []

        self.in_cell_heading = False
        self.cell_heading_buf: list[str] = []
        self.in_blockquote = False

        self.entries: dict[str, dict[str, str]] = {}
        self.base_stats: dict[str, int | float] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "div":
            classes = set((attr_map.get("class") or "").split())
            self.div_classes.append(classes)

            if "subSectionTitle" in classes:
                self.in_section_title = True
                self.section_title_buf = []
                return

            if "bb_table" in classes:
                self.table_depth += 1
                return

            if self.table_depth == 0 and "bb_h1" in classes:
                self.in_outer_h1 = True
                self.outer_h1_buf = []
                return

            if self.table_depth == 1 and "bb_table_tr" in classes:
                self.in_row = True
                self.cell_idx = 0
                self.row_img = None
                self.row_heading = None
                self.row_heading_tag = ""
                self.row_quote = []
                self.row_notes = []
                self.row_cells = []
                return

            if self.in_row and self.table_depth == 1 and "bb_table_td" in classes:
                self.cell_idx += 1
                self.row_cells.append([])
                return

            if (
                self.in_row
                and self.table_depth == 1
                and self.cell_idx == 2
                and ("bb_h1" in classes or "bb_h3" in classes)
            ):
                if not self.row_heading:
                    self.row_heading_tag = "bb_h1" if "bb_h1" in classes else "bb_h3"
                self.in_cell_heading = True
                self.cell_heading_buf = []
                return

        elif (
            tag == "blockquote"
            and self.in_row
            and self.table_depth == 1
            and self.cell_idx == 2
        ):
            self.in_blockquote = True

        elif (
            tag == "img"
            and self.in_row
            and self.table_depth == 1
            and self.cell_idx == 1
        ):
            src = attr_map.get("src") or ""
            if "steamusercontent.com/ugc/" in src and not self.row_img:
                self.row_img = src

        elif tag == "meta" and attr_map.get("property") == "og:image":
            content = attr_map.get("content") or ""
            if "steamusercontent.com/ugc/" in content:
                self.entries["__guide_preview__"] = {
                    "name": "",
                    "img": content.split("?", 1)[0],
                    "tooltip": "",
                    "notes": "",
                }

        elif tag == "br":
            if self.in_blockquote:
                self.row_quote.append("\n")
            elif (
                self.in_row
                and self.table_depth == 1
                and self.cell_idx == 2
                and not self.in_cell_heading
            ):
                self.row_notes.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "blockquote" and self.in_blockquote:
            self.in_blockquote = False
            return

        if tag != "div" or not self.div_classes:
            return
        classes = self.div_classes.pop()

        if "subSectionTitle" in classes and self.in_section_title:
            self.in_section_title = False
            self.current_section = "".join(self.section_title_buf).strip()
            self.pending_h1 = None
            self.table_parent = None
            return

        if self.in_outer_h1 and "bb_h1" in classes:
            self.in_outer_h1 = False
            self.pending_h1 = "".join(self.outer_h1_buf).strip()
            self.table_parent = self.pending_h1
            return

        if self.in_cell_heading and ("bb_h1" in classes or "bb_h3" in classes):
            self.in_cell_heading = False
            txt = "".join(self.cell_heading_buf).strip()
            if txt and not self.row_heading:
                self.row_heading = txt
                if self.row_heading_tag == "bb_h1":
                    self.table_parent = txt
            return

        if self.in_row and self.table_depth == 1 and "bb_table_tr" in classes:
            self._finalize_row()
            self.in_row = False
            return

        if "bb_table" in classes:
            self.table_depth = max(0, self.table_depth - 1)
            if self.table_depth == 0:
                self.pending_h1 = None

    def handle_data(self, data: str) -> None:
        if self.in_section_title:
            self.section_title_buf.append(data)
            return
        if self.in_outer_h1:
            self.outer_h1_buf.append(data)
            return
        if not self.in_row:
            return
        if self.table_depth == 1 and self.row_cells:
            self.row_cells[-1].append(data)
        if self.in_cell_heading:
            self.cell_heading_buf.append(data)
        elif self.in_blockquote:
            self.row_quote.append(data)
        elif self.table_depth == 1 and self.cell_idx == 2:
            self.row_notes.append(data)

    def _finalize_row(self) -> None:
        sec_low = self.current_section.lower()
        if "appendix" in sec_low or "weapon" in sec_low:
            return

        if "base stats" in sec_low and len(self.row_cells) >= 2:
            label = " ".join("".join(self.row_cells[0]).split()).lower()
            val_txt = " ".join("".join(self.row_cells[1]).split())
            m = re.search(r"(\d+(?:\.\d+)?)", val_txt)
            if m:
                num: int | float = (
                    float(m.group(1)) if "." in m.group(1) else int(m.group(1))
                )
                if label.startswith("health (alive)"):
                    self.base_stats["Health"] = num
                elif label.startswith("toughness max"):
                    self.base_stats["Toughness"] = num
                elif label.startswith("crit chance"):
                    self.base_stats["Crit Chance %"] = num
                elif label.startswith("stamina base_stamina"):
                    self.base_stats["Stamina"] = num
                elif label.startswith("coherency radius"):
                    self.base_stats["Coherency Radius (m)"] = num
                elif (
                    label.startswith("toughness")
                    and "on melee" not in label
                    and "damage" not in label
                    and "regen" not in label
                ):
                    self.base_stats["Toughness"] = num
                elif label.startswith("stamina") and "regen" not in label:
                    self.base_stats["Stamina"] = num
            return

        title = (self.row_heading or self.pending_h1 or "").strip()
        quote = re.sub(r"\n{3,}", "\n\n", "".join(self.row_quote)).strip()
        notes_raw = re.sub(r"\n{3,}", "\n\n", "".join(self.row_notes)).strip()
        # Keep notes concise by stripping leading internal stat_buff debug lines if long
        notes = notes_raw[:900].strip() if notes_raw else ""

        if "small node" in sec_low:
            kind = "stat"
        elif "blitz" in sec_low:
            kind = "subnode" if self.row_heading_tag == "bb_h3" else "blitz"
        elif "aura" in sec_low:
            kind = "subnode" if self.row_heading_tag == "bb_h3" else "aura"
        elif "combat ability" in sec_low:
            kind = "subnode" if self.row_heading_tag == "bb_h3" else "ability"
        elif "keystone" in sec_low:
            kind = "keystone_mod" if self.row_heading_tag == "bb_h3" else "keystone"
        else:
            kind = "talent"

        if title and (self.row_img or quote):
            entry = {
                "name": title,
                "img": self.row_img or "",
                "tooltip": quote,
                "notes": notes,
                "kind": kind,
                "parent": (self.table_parent or "")
                if self.row_heading_tag == "bb_h3"
                else "",
            }
            candidates = [title] + [p.strip() for p in title.split("/") if p.strip()]
            for cand in candidates:
                key = normalize_name(cand)
                if key and key not in self.entries:
                    self.entries[key] = entry


_FUZZY_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "your",
        "you",
        "that",
        "this",
        "are",
        "have",
        "has",
        "into",
        "all",
        "any",
        "per",
        "when",
        "while",
        "after",
        "loc",
        "talent",
        "desc",
        "description",
        "passive",
        "ability",
        "node",
        "buff",
        "base",
        "improved",
        "new",
        "clarified",
        "expanded",
        "alt",
        "psyker",
        "veteran",
        "zealot",
        "ogryn",
        "adamant",
        "broker",
        "cryptic",
        "dauntless",
    }
)

_FUZZY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "vent": ("quell", "quelling"),
    "venting": ("quell", "quelling"),
    "warpfire": ("soulblaze",),
    "soul": ("warp", "charge"),
    "souls": ("warp", "charge"),
    "tdr": ("toughness", "damage", "reduction"),
    "dr": ("damage", "reduction", "resistance"),
    "cd": ("cooldown",),
    "cdr": ("cooldown", "reduction"),
    "crit": ("critical",),
    "crits": ("critical",),
    "regen": ("regeneration", "replenish"),
    "tox": ("toxin",),
    "dmg": ("damage",),
    "bfg": ("ogryn", "monstrosities", "monster"),
    "heavies": ("heavy", "melee"),
    "atk": ("attack",),
}


def _fuzzy_tokens(text: str) -> set[str]:
    out: set[str] = set()
    for tok in re.findall(r"[a-z0-9]+", text.lower()):
        if len(tok) <= 1 or tok in _FUZZY_STOPWORDS or tok.isdigit():
            continue
        out.add(tok)
        if tok in _FUZZY_SYNONYMS:
            out.update(_FUZZY_SYNONYMS[tok])
    return out


def _parent_matches(parent_field: str, owner_name: str) -> bool:
    if not parent_field or not owner_name:
        return False
    owner_parts = {normalize_name(p) for p in owner_name.split("/") if p.strip()}
    parent_parts = {normalize_name(p) for p in parent_field.split("/") if p.strip()}
    return bool(owner_parts & parent_parts)


def _extract_tmeta_numbers(
    tmeta: dict[str, Any],
    settings_nums: dict[str, int | float],
    archetype: str,
) -> set[str]:
    fvals = tmeta.get("format_values") or {}
    if not fvals:
        return set()
    arch_re = re.compile(rf"^talent_settings\.{re.escape(archetype)}(?:_\d+)?\.")
    suffix_map = {arch_re.sub("", k): v for k, v in settings_nums.items()}
    nums: set[str] = set()
    for info in fvals.values():
        raw_val = info.get("value", "")
        num: float | int | None = None
        if re.fullmatch(r"-?\d+(?:\.\d+)?", raw_val):
            num = float(raw_val)
        elif m_ts := re.match(r"^talent_settings(?:_\d+)?\.(.+)$", raw_val):
            num = settings_nums.get(raw_val) or suffix_map.get(m_ts.group(1))
        if num is None:
            continue
        val = abs(float(num))
        if info.get("format_type") == "percentage":
            val = round(val * 100, 2)
        nums.add(f"{int(val)}" if val == int(val) else f"{val:g}")
    return nums


def _type_compat_score(ntype: str, ekind: str) -> float:
    if ntype == ekind:
        return 6.0
    if ntype == "stat" or ekind == "stat":
        return -50.0
    if ntype in {"ability", "blitz", "aura", "subnode"} and ekind in {
        "ability",
        "blitz",
        "aura",
        "subnode",
    }:
        return 2.0
    if ntype in {"keystone", "keystone_mod"} and ekind in {"keystone", "keystone_mod"}:
        return 1.5
    if ntype == "talent" and ekind in {"subnode", "keystone_mod"}:
        return 0.0
    if ekind == "talent" and ntype in {"subnode", "keystone_mod"}:
        return 0.0
    return -10.0


def fuzzy_match_steam_entries(
    unmatched: list[dict[str, Any]],
    resolved_names: dict[str, str],
    steam_entries: dict[str, dict[str, str]],
    used_names: set[str],
    settings_nums: dict[str, int | float],
    archetype: str,
) -> dict[str, tuple[dict[str, str], float, str]]:
    """Match remaining unmatched Lua nodes to unused kuli Steam guide entries."""
    unique_entries: list[dict[str, str]] = []
    seen_entry_names: set[str] = set()
    for k, entry in steam_entries.items():
        if k == "__guide_preview__":
            continue
        ename = entry.get("name", "")
        if ename and ename not in seen_entry_names:
            seen_entry_names.add(ename)
            unique_entries.append(entry)

    entry_meta = [
        (
            e,
            _fuzzy_tokens(f"{e.get('name', '')} {e.get('tooltip', '')}"),
            _fuzzy_tokens(e.get("notes", "")[:450]),
            set(re.findall(r"\d+(?:\.\d+)?", e.get("tooltip", ""))),
        )
        for e in unique_entries
    ]

    matches: dict[str, tuple[dict[str, str], float, str]] = {}
    stages = [
        [u for u in unmatched if u["ntype"] not in {"subnode", "keystone_mod"}],
        [u for u in unmatched if u["ntype"] in {"subnode", "keystone_mod"}],
    ]

    for stage_items in stages:
        remaining = list(stage_items)

        # Step A: 1-to-1 elimination for unique primary types or parent modifier groups
        by_bucket: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for u in remaining:
            owner_name = resolved_names.get(u.get("owner_id") or "", "")
            by_bucket.setdefault((u["ntype"], owner_name), []).append(u)

        eliminated_nids: set[str] = set()
        for (ntype, owner_name), group in by_bucket.items():
            if len(group) != 1:
                continue
            u = group[0]
            if ntype in {"ability", "blitz", "aura", "keystone"}:
                cands = [
                    e
                    for e in unique_entries
                    if e["name"] not in used_names and e.get("kind") == ntype
                ]
                if len(cands) == 1:
                    e = cands[0]
                    matches[u["nid"]] = (e, 99.0, f"sole remaining {ntype}")
                    used_names.add(e["name"])
                    resolved_names[u["nid"]] = e["name"]
                    eliminated_nids.add(u["nid"])
            elif owner_name:
                cands = [
                    e
                    for e in unique_entries
                    if e["name"] not in used_names
                    and _parent_matches(e.get("parent", ""), owner_name)
                ]
                if len(cands) == 1:
                    e = cands[0]
                    matches[u["nid"]] = (
                        e,
                        99.0,
                        f"sole remaining mod under {owner_name.split('/', 1)[0].strip()}",
                    )
                    used_names.add(e["name"])
                    resolved_names[u["nid"]] = e["name"]
                    eliminated_nids.add(u["nid"])

        remaining = [u for u in remaining if u["nid"] not in eliminated_nids]

        # Step B: Greedy best-first scoring across unused entries
        scored: list[tuple[float, dict[str, Any], dict[str, str]]] = []
        for u in remaining:
            tmeta = u["tmeta"]
            fv_keys = " ".join((tmeta.get("format_values") or {}).keys())
            fv_vals = " ".join(
                str(info.get("value", ""))
                for info in (tmeta.get("format_values") or {}).values()
            )
            node_toks = _fuzzy_tokens(
                f"{u['raw_talent']} {u['disp_key']} {u['desc_key']} {fv_keys} {fv_vals} {u.get('ed_desc') or ''}"
            )
            node_nums = _extract_tmeta_numbers(tmeta, settings_nums, archetype)
            owner_name = resolved_names.get(u.get("owner_id") or "", "")

            for e, tip_toks, note_toks, tip_nums in entry_meta:
                ekind = e.get("kind", "talent")
                if ekind != "stat" and e["name"] in used_names:
                    continue
                score = _type_compat_score(u["ntype"], ekind)
                if score <= -20.0:
                    continue

                eparent = e.get("parent", "")
                if owner_name and eparent:
                    score += 25.0 if _parent_matches(eparent, owner_name) else -25.0

                tip_hits = len(node_toks & tip_toks)
                note_hits = len((node_toks & note_toks) - tip_toks)
                all_entry_toks = tip_toks | note_toks
                jaccard = (
                    len(node_toks & all_entry_toks) / len(node_toks | all_entry_toks)
                    if (node_toks and all_entry_toks)
                    else 0.0
                )
                num_hits = min(3, len(node_nums & tip_nums))
                score += (
                    tip_hits * 3.5 + note_hits * 2.0 + jaccard * 10.0 + num_hits * 2.5
                )

                if score >= 8.0 and (
                    tip_hits + note_hits > 0
                    or (owner_name and _parent_matches(eparent, owner_name))
                ):
                    scored.append((score, u, e))

        scored.sort(key=lambda x: x[0], reverse=True)
        for score, u, e in scored:
            nid = u["nid"]
            if nid in matches:
                continue
            if e.get("kind") != "stat" and e["name"] in used_names:
                continue
            matches[nid] = (e, round(score, 1), f"score {score:.1f}")
            if e.get("kind") != "stat":
                used_names.add(e["name"])
            resolved_names[nid] = e["name"]

    return matches


def load_steam_guide(
    guide_arg: str | None,
    html_path: Path | None,
    archetype: str,
    cookie_file: Path | None = None,
    refresh: bool = False,
) -> tuple[dict[str, dict[str, str]], dict[str, int | float]]:
    html_text = ""
    if html_path is not None:
        if not html_path.exists():
            raise FileNotFoundError(f"Steam guide HTML not found: {html_path}")
        html_text = html_path.read_text(encoding="utf-8", errors="replace")
    elif guide_arg:
        gid = (
            KULI_GUIDE_IDS.get(archetype) if guide_arg.lower() == "auto" else guide_arg
        )
        if not gid:
            print(
                f"Warning: no default kuli Steam guide ID for archetype '{archetype}'."
            )
            return {}, {}

        cache_dir = Path("./state")
        cache_dir.mkdir(exist_ok=True)
        cache_file = cache_dir / f"guide_{gid}.html"

        if cache_file.exists() and not refresh:
            print(
                f"Using cached Steam guide -> {cache_file} (pass --refresh-guide to re-fetch)"
            )
            html_text = cache_file.read_text(encoding="utf-8", errors="replace")
        else:
            url = f"https://steamcommunity.com/sharedfiles/filedetails/?id={gid}"
            headers = {
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:146.0) Gecko/20100101 Firefox/146.0",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.5",
                "Sec-Fetch-Dest": "document",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "none",
            }
            cookie = os.environ.get("STEAM_COOKIE", "").strip()
            if cookie_file and cookie_file.exists():
                cookie = cookie_file.read_text(encoding="utf-8").strip()
            if cookie:
                headers["Cookie"] = cookie

            print(f"Fetching kuli Steam guide {gid}...")
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=25) as resp:
                html_text = resp.read().decode("utf-8", errors="replace")
            cache_file.write_text(html_text, encoding="utf-8")
    else:
        return {}, {}

    parser = KuliGuideParser()
    parser.feed(html_text)
    print(
        f"Parsed {len(parser.entries)} talents & {len(parser.base_stats)} base stats from Steam guide."
    )
    return parser.entries, parser.base_stats


def humanize_id(talent_id: str, archetype: str) -> str:
    """Turn an internal talent ID into a readable fallback title."""
    base_stat_labels = {
        "base_toughness_node_buff": "Toughness Boost",
        "base_toughness_damage_reduction_node_buff": "Toughness Damage Reduction",
        "base_health_node_buff": "Health Boost",
        "base_crit_chance_node_buff": "Critical Chance Boost",
        "base_melee_damage_node_buff": "Melee Damage Boost",
        "base_ranged_damage_node_buff": "Ranged Damage Boost",
        "base_movement_speed_node_buff": "Movement Speed Boost",
        "base_stamina_node_buff": "Stamina Boost",
        "base_peril_decay_node_buff": "Peril Resistance",
        "base_reload_speed_node_buff": "Reload Speed Boost",
        "base_stamina_cost_node_buff": "Stamina Cost Reduction",
        "base_suppression_node_buff": "Suppression Boost",
        "base_cleave_node_buff": "Cleave Boost",
        "base_impact_node_buff": "Impact Boost",
        "base_toxin_power_boost": "Toxin Damage Boost",
        "base_toxin_damage_node_buff": "Toxin Damage Boost",
        "base_damage_node_buff": "Damage Boost",
        "base_attack_speed_node_buff": "Attack Speed Boost",
    }
    for pfx, label in base_stat_labels.items():
        if talent_id.startswith(pfx):
            return label

    cleaned = re.sub(rf"^{re.escape(archetype)}_", "", talent_id)
    cleaned = re.sub(r"^(?:passive|ability|keystone|tactical|aura)_", "", cleaned)
    cleaned = re.sub(r"__\d+$", "", cleaned)
    return cleaned.replace("_", " ").strip().title() or talent_id


def clean_loc_text(text: str) -> str:
    cleaned = COLOR_TAG_RE.sub("", text).replace("\\n", "\n")
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def detect_img_ext(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ".png"


def download_icon(
    node_id: str, url: str, icons_dir: Path, rel_prefix: str
) -> tuple[str, str]:
    for ext in (".png", ".jpg", ".webp"):
        existing = icons_dir / f"{node_id}{ext}"
        if existing.exists() and existing.stat().st_size > 0:
            return node_id, f"{rel_prefix}/{existing.name}"

    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = resp.read()
    if data.lstrip().startswith((b"<!DOCTYPE", b"<html", b"<HTML")):
        raise ValueError(f"Received HTML instead of image for {node_id}")
    dest = icons_dir / f"{node_id}{detect_img_ext(data)}"
    dest.write_bytes(data)
    return node_id, f"{rel_prefix}/{dest.name}"


def resolve_repo_paths(
    repo: Path | None,
    archetype: str,
    tree_path: Path | None,
    talents_path: Path | None,
    settings_path: Path | None,
) -> tuple[Path, list[Path], Path | None]:
    talent_files: list[Path] = []
    if repo is not None:
        if tree_path is None:
            tree_path = (
                repo
                / f"scripts/ui/views/talent_builder_view/layouts/{archetype}_tree.lua"
            )
        if talents_path is None:
            cand = (
                repo
                / f"scripts/settings/ability/archetype_talents/talents/{archetype}_talents.lua"
            )
            if cand.exists():
                talents_path = cand
        base_talents = (
            repo / "scripts/settings/ability/archetype_talents/talents/base_talents.lua"
        )
        if base_talents.exists():
            talent_files.append(base_talents)
        if settings_path is None:
            cand = repo / f"scripts/settings/talent/talent_settings_{archetype}.lua"
            if cand.exists():
                settings_path = cand

    if talents_path is not None and talents_path.exists():
        talent_files.append(talents_path)

    if tree_path is None or not tree_path.exists():
        raise FileNotFoundError(f"Tree Lua file not found: {tree_path}")
    return tree_path, talent_files, settings_path


def assign_stable_node_ids(
    lua_nodes: list[dict[str, Any]],
    existing_ids: set[str],
) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    """Assign collision-free, deterministic node IDs (handles duplicate stat nodes)."""
    ordered = sorted(
        lua_nodes,
        key=lambda n: (
            round(float(n["y"]), 1),
            round(float(n["x"]), 1),
            n["widget_name"],
        ),
    )
    start_nodes = [n for n in ordered if n["type"] == "start"]

    base_names: dict[str, str] = {}
    for idx, ln in enumerate(start_nodes, start=1):
        if len(start_nodes) == 1 and "hub_faith" in existing_ids:
            base_names[ln["widget_name"]] = "hub_faith"
        elif len(start_nodes) == 1:
            base_names[ln["widget_name"]] = "start"
        else:
            base_names[ln["widget_name"]] = f"start__{idx}"

    non_start = [n for n in ordered if n["type"] != "start"]
    counts = Counter(n.get("talent") or n["widget_name"] for n in non_start)
    seen_dup: Counter[str] = Counter()

    widget_to_id: dict[str, str] = {}
    id_to_lua: dict[str, dict[str, Any]] = {}

    for ln in ordered:
        w = ln["widget_name"]
        if ln["type"] == "start":
            nid = base_names[w]
        else:
            raw_id = ln.get("talent") or w
            if counts[raw_id] > 1:
                seen_dup[raw_id] += 1
                nid = f"{raw_id}__{seen_dup[raw_id]}"
            else:
                nid = raw_id
        widget_to_id[w] = nid
        id_to_lua[nid] = ln

    return widget_to_id, id_to_lua


def sync_havoc_json(repo: Path, out_dir: Path) -> Path:
    """Generate <out-dir>/presets/havoc.json for all Havoc ranks from Darktide-Source-Code."""
    cfg_path = repo / "scripts/settings/havoc/havoc_modifier_config.lua"
    buff_path = repo / "scripts/settings/buff/havoc_modifier_buff_templates.lua"
    settings_path = repo / "scripts/settings/havoc_settings.lua"
    for p in (cfg_path, buff_path, settings_path):
        if not p.exists():
            raise FileNotFoundError(f"Missing Havoc Lua file: {p}")

    # 1. Parse cumulative per-rank modifier upgrades (ranks 1..40)
    cfg_text = cfg_path.read_text(encoding="utf-8")
    m_cfg = re.search(r"havoc_modifier_config\s*=\s*\{", cfg_text)
    if not m_cfg:
        raise ValueError(f"Could not locate havoc_modifier_config table in {cfg_path}")
    rank_configs = parse_lua_table(cfg_text[m_cfg.end() - 1 :])

    # 2. Parse actual tiered player/minion buff values
    buff_text = buff_path.read_text(encoding="utf-8")
    tiered_buffs: dict[str, dict[str, Any]] = {}
    for m in re.finditer(
        r'_add_tiered_stat_buff_templates\(\s*"([^"]+)"\s*,', buff_text
    ):
        brace = buff_text.find("{", m.end())
        if brace != -1:
            parsed = parse_lua_table(buff_text[brace:])
            if isinstance(parsed, dict):
                tiered_buffs[m.group(1)] = parsed

    def get_buff_tiers(name_prefix: str, stat_key: str) -> list[int | float]:
        for fmt, tbl in tiered_buffs.items():
            if fmt.startswith(name_prefix) and isinstance(tbl.get(stat_key), list):
                return tbl[stat_key]
        return []

    hp_tiers = get_buff_tiers("havoc_health_modifier_", "max_health_modifier")
    tough_tiers = get_buff_tiers("havoc_toughness_modifier_", "toughness")
    regen_tiers = get_buff_tiers(
        "havoc_toughness_regen_modifier_", "toughness_regen_rate_modifier"
    )
    vent_tiers = get_buff_tiers("havoc_vent_speed_reduction_", "vent_warp_charge_speed")
    corr_tiers = get_buff_tiers("", "permanent_damage_ratio")

    # 3. Parse ammo & enemy scaling values from havoc_settings.lua
    set_text = settings_path.read_text(encoding="utf-8")
    m_mod = re.search(r"modifier_templates\s*=\s*\{", set_text)
    mod_templates = parse_lua_table(set_text[m_mod.end() - 1 :]) if m_mod else {}

    def get_template_vals(group: str, key: str) -> list[int | float]:
        items = mod_templates.get(group, []) if isinstance(mod_templates, dict) else []
        return [e[key] for e in items if isinstance(e, dict) and key in e]

    ammo_tiers = get_template_vals("ammo_pickup_modifier", "ammo_pickup_modifier")
    melee_pwr_tiers = get_template_vals(
        "melee_minion_power_level_buff", "melee_minion_power_level_modifier"
    )
    elite_hp_tiers = get_template_vals("buff_elites", "modify_elite_health")

    def tier_val(arr: list[int | float], lvl: int) -> int | float | None:
        return arr[lvl - 1] if 1 <= lvl <= len(arr) else None

    active: dict[str, int] = {}
    ranks_out: dict[str, dict[str, Any]] = {}

    for rank_num, changes in enumerate(rank_configs, start=1):
        if isinstance(changes, dict):
            for k, v in changes.items():
                if isinstance(v, (int, float)):
                    active[k] = max(active.get(k, 0), int(v))

        modifiers: dict[str, dict[str, int | float]] = {}
        notes: list[str] = []

        if (
            v := tier_val(hp_tiers, active.get("reduce_health_and_wounds", 0))
        ) is not None:
            modifiers["Health"] = {"pct": round(v * 100)}
        if (v := tier_val(tough_tiers, active.get("reduce_toughness", 0))) is not None:
            modifiers["Toughness"] = {"flat": v}
        if (
            v := tier_val(regen_tiers, active.get("reduce_toughness_regen", 0))
        ) is not None:
            notes.append(f"Coherency Toughness Regen: {round(v * 100):+d}%")
        if (
            v := tier_val(ammo_tiers, active.get("ammo_pickup_modifier", 0))
        ) is not None:
            notes.append(f"Ammo Pickup Capacity: {round(v * 100)}%")
        if (
            v := tier_val(vent_tiers, active.get("havoc_vent_speed_reduction", 0))
        ) is not None:
            notes.append(
                f"Psyker Quell Interval: {round(v * 100)}% (slower active quelling)"
            )
        if (
            v := tier_val(corr_tiers, active.get("melee_minion_permanent_damage", 0))
        ) is not None:
            notes.append(f"Enemy Melee Corruption: {round(v * 100)}%")
        if (
            v := tier_val(
                melee_pwr_tiers, active.get("melee_minion_power_level_buff", 0)
            )
        ) is not None:
            notes.append(f"Enemy Melee Damage: +{round(v * 100)}%")
        if (v := tier_val(elite_hp_tiers, active.get("buff_elites", 0))) is not None:
            notes.append(f"Elite / Specialist HP: +{round(v * 100)}%")

        ranks_out[str(rank_num)] = {
            "label": f"Havoc {rank_num}",
            "modifiers": modifiers,
            "notes": notes,
        }

    presets_dir = out_dir / "presets"
    presets_dir.mkdir(parents=True, exist_ok=True)
    out_path = presets_dir / "havoc.json"
    out_path.write_text(
        json.dumps({"ranks": ranks_out}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote {len(ranks_out)} Havoc ranks -> {out_path}")
    return out_path


# Baseline class-specific stats always shown in the Stats tab
ARCHETYPE_CLASS_STATS: dict[str, dict[str, int | float]] = {
    "psyker": {
        "Quell Speed %": 0,
        "Peril Generation %": 0,
        "Passive Quelling %": 0,
        "Warp Damage %": 0,
        "Blitz Damage %": 0,
        "Ability Cooldown Reduction %": 0,
        "Toughness DR %": 0,
        "Toughness Replenishment %": 0,
        "Effective Dodges": 0,
    },
    "veteran": {
        "Ranged Damage %": 25,  # Class Iconic: Guardsman
        "Melee Damage %": 0,
        "Weakspot Damage %": 0,
        "Rending %": 0,
        "Ammo Reserve %": 0,
        "Reload Speed %": 0,
        "Clip Size %": 0,
        "Weapon Swap Speed %": 0,
        "Toughness DR %": 0,
    },
    "zealot": {
        "Melee Attack Speed %": 0,
        "Melee Damage %": 0,
        "Toughness DR %": 0,
        "Corruption Resistance %": 0,
        "Sprint Speed %": 0,
        "Movement Speed %": 0,
    },
    "ogryn": {
        "Toughness DR %": 0,
        "Damage Resistance %": 0,
        "Melee Damage %": 0,
        "Ammo Reserve %": 0,
        "Reload Speed %": 0,
    },
    "dauntless": {
        "Max Faith": 100,
        "Faith Regen /s": 1,
        "Faith Cost Reduction %": 0,
        "Toughness DR %": 0,
        "Toughness Replenishment %": 0,
        "Corruption Resistance %": 0,
    },
}

# Explicit passive stats for nodes with non-standard tooltips (e.g. "+X%" or subnodes)
TALENT_STATS_OVERRIDES: dict[str, dict[str, int | float]] = {
    "psyker_cooldown_aura_improved": {"Ability Cooldown Reduction %": 10},
    "psyker_increased_blitz_damage": {"Blitz Damage %": 20},
    "veteran_extra_grenade": {"Max Grenades": 1},
}

_CONDITIONAL_RE = re.compile(
    r"\b(?:when|while|after|if|until|unless|whenever|during|based on|up to|"
    r"per stack|for each|stacks?\s+\d+|lasts?\s+\d|for\s+\d+(?:\.\d+)?s\b|"
    r"over\s+\d+(?:\.\d+)?s\b|cooldown|chance\s+to|next\s+\w+|first\s+\d+%?|"
    r"killing|hitting|dodging|blocking|sprinting|sliding|reloading|quelling|"
    r"on\s+(?:kill|hit|melee|ranged|weakspot|crit|critical|dodge|successful|"
    r"reload|leaving|gaining|using|taking|ability|elite|specialist))\b",
    re.IGNORECASE,
)


def _clean_num(s: str) -> int | float:
    val = float(s)
    return int(val) if val.is_integer() else val


_LOC_NOISE_TOKENS = frozenset(
    {
        "loc",
        "talent",
        "desc",
        "description",
        "expanded",
        "clarified",
        "new",
        "alt",
        "updated",
        "revised",
        "base",
        "v2",
        "v3",
    }
)


def _loc_key_tokens(key: str) -> list[str]:
    raw = [t for t in key.lower().split("_") if t and t not in _LOC_NOISE_TOKENS]
    deduped: list[str] = []
    for tok in raw:
        if not deduped or deduped[-1] != tok:
            deduped.append(tok)
    return deduped


def match_ed_comment_name(
    desc_key: str,
    disp_key: str,
    comment_names: dict[str, str],
) -> str | None:
    """Match a Lua loc key to Enhanced Descriptions titles, surviving minor key renames."""
    if desc_key in comment_names:
        return comment_names[desc_key]
    if disp_key in comment_names:
        return comment_names[disp_key]
    if not desc_key or not comment_names:
        return None

    target_tokens = _loc_key_tokens(desc_key)
    if not target_tokens:
        return None
    target_stem = "_".join(target_tokens)
    target_set = set(target_tokens)

    # Pass 1: exact stem match after stripping noise/version tokens & duplicate words
    stem_hits = [
        title
        for k, title in comment_names.items()
        if "_".join(_loc_key_tokens(k)) == target_stem
    ]
    if len(stem_hits) == 1:
        return stem_hits[0]

    # Pass 2: high-confidence token overlap (survives inserted words like "_seconds_")
    scored: list[tuple[float, str]] = []
    for k, title in comment_names.items():
        ktoks = set(_loc_key_tokens(k))
        if not ktoks:
            continue
        inter = len(target_set & ktoks)
        jaccard = inter / len(target_set | ktoks)
        if inter >= 3 and jaccard >= 0.72:
            scored.append((jaccard, title))

    if scored:
        scored.sort(key=lambda x: x[0], reverse=True)
        if len(scored) == 1 or scored[0][0] > scored[1][0]:
            return scored[0][1]
    return None


_CONDITIONAL_RE = re.compile(
    r"\b(?:when|while|after|if|until|unless|whenever|during|based on|up to|"
    r"per stack|per\s+\d+|for each|for every|every\s+\d+|stacks?\s+\d+|"
    r"lasts?\s+\d|for\s+\d+(?:\.\d+)?\s*s(?:ec(?:ond)?s?)?\b|"
    r"over\s+\d+(?:\.\d+)?\s*s(?:ec(?:ond)?s?)?\b|cooldown|chance\s+to|"
    r"next\s+\w+|first\s+(?:\d+%?|enemy|target)|within\s+\d+|above\s+\d+%?|"
    r"below\s+\d+%?|scaling\s+down|depending\s+on|missing|available|spent|"
    r"killing|hitting|dodging|blocking|sprinting|sliding|reloading|quelling|"
    r"charging|winding|aiming|bracing|shooting|pushing|taking|activating|"
    r"entering|leaving|triggering|wielding|backstab\w*|flank\w*|pounced|"
    r"staggered|suppressed|bleeding|burning|electrocuted|toxined|marked|"
    r"not targeting|enemies\s+[^.]*\b(?:deal|take|receive)|monstrosities\s+deal|"
    r"allies\s+you|cyber[- ]?mastiff|companion|overload|stealth|empty|"
    r"on\s+(?:kill|hit|melee|ranged|weakspot|crit|critical|dodge|successful|"
    r"reload|leaving|gaining|using|taking|ability|elite|specialist|block|"
    r"perfect|stagger\w*|push|chained|ally|damage|activating))\b",
    re.IGNORECASE,
)


def _clean_num(s: str) -> int | float:
    val = float(s)
    return int(val) if val.is_integer() else val


def _split_stat_clauses(desc: str) -> list[str]:
    """Keep colon-headed bullet blocks together so triggers aren't split from their values."""
    clauses: list[str] = []
    for block in re.split(r"\n{2,}", desc.strip()):
        blk = block.strip()
        if not blk:
            continue
        if ":" in blk and "\n" in blk:
            clauses.append(" ".join(blk.splitlines()))
        else:
            clauses.extend(re.split(r"(?<=[.!?])\s+|\n+|,\s+in addition,\s+", blk))
    return clauses


def extract_passive_stats(
    talent_id: str,
    node_type: str,
    desc: str,
    base_stats: dict[str, int | float],
) -> dict[str, int | float]:
    """Extract unconditional passive numeric stats from resolved tooltip text."""
    if talent_id in TALENT_STATS_OVERRIDES:
        return dict(TALENT_STATS_OVERRIDES[talent_id])
    if (
        node_type not in {"stat", "talent", "aura"}
        or not desc
        or desc.startswith("[TODO:")
    ):
        return {}

    stats: dict[str, int | float] = {}
    clauses = _split_stat_clauses(desc)

    pct_patterns: list[tuple[str, str]] = [
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+(?:Reduced\s+)?Toughness\s+Damage\s+Reduction",
            "Toughness DR %",
        ),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Damage\s+Resistance",
            "Damage Resistance %",
        ),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Max(?:imum)?\s+Health", "Health %"),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Toughness\s+Replenishment\b",
            "Toughness Replenishment %",
        ),
        (
            r"(?<![+-])(-\d+(?:\.\d+)?)%\s+Toughness\s+Replenished\b",
            "Toughness Replenishment %",
        ),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Corruption\s+Resistance",
            "Corruption Resistance %",
        ),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Melee\s+Critical\s+(?:Hit\s+|Strike\s+)?Chance",
            "Melee Crit Chance %",
        ),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Ranged\s+Critical\s+(?:Hit\s+|Strike\s+)?Chance",
            "Ranged Crit Chance %",
        ),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Critical\s+(?:Hit\s+|Strike\s+)?Chance",
            "Crit Chance %",
        ),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Melee\s+Finesse", "Melee Finesse %"),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Weak\s*spot\s+Damage", "Weakspot Damage %"),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Melee\s+Attack\s+Speed",
            "Melee Attack Speed %",
        ),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Melee\s+(?:Attack\s+)?Damage",
            "Melee Damage %",
        ),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Ranged\s+Damage", "Ranged Damage %"),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Ranged\s+Cleave", "Ranged Cleave %"),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Ranged\s+Attack\s+Suppression",
            "Suppression %",
        ),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Damage\s+on\s+Warp[- ]Attacks?",
            "Warp Damage %",
        ),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+(?:Base\s+)?Damage\s+(?:against|vs\.?|to|\()\s*Elites?",
            "Damage vs Elites %",
        ),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+(?:Base\s+)?Damage\s+(?:against|vs\.?|to|\()\s*Ogryns?",
            "Damage vs Ogryns & Monsters %",
        ),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Rending", "Rending %"),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Peril\s+Generation", "Peril Generation %"),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Passive\s+Quelling", "Passive Quelling %"),
        (
            r"(?:(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Quell\s+Speed|Quell\s+Speed\s+by\s+([+-]?\d+(?:\.\d+)?)%)",
            "Quell Speed %",
        ),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Movement\s+Speed", "Movement Speed %"),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Sprint\s+Speed", "Sprint Speed %"),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Dodge\s+duration", "Dodge Duration %"),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+(?:Weapon\s+)?Swap\s+Speed",
            "Weapon Swap Speed %",
        ),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Reload\s+Speed", "Reload Speed %"),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Clip\s+Size", "Clip Size %"),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+(?:to\s+your\s+Maximum\s+)?Ammo(?:\s+(?:Reserve|Capacity))?\b",
            "Ammo Reserve %",
        ),
        (
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+(?:Assist\s+Speed\s*&\s*)?Revive\s+Speed",
            "Revive Speed %",
        ),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Stamina\s+Regen", "Stamina Regen %"),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Cleave\b", "Cleave %"),
        (r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+Impact\b", "Impact %"),
    ]

    for clause in clauses:
        c = clause.strip()
        if not c or _CONDITIONAL_RE.search(c):
            continue

        # Flat stats
        if (
            m := re.search(
                r"(?<![+-])([+-]?\d+(?:\.\d+)?)\s+Toughness\b(?!\s*(?:Damage|Replenish|Regen))",
                c,
                re.IGNORECASE,
            )
        ) and f"{m.group(1)}%" not in c:
            stats["Toughness"] = _clean_num(
                f"{stats.get('Toughness', 0) + _clean_num(m.group(1)):.2f}"
            )

        if (
            m := re.search(
                r"(?<![+-])([+-]?\d+(?:\.\d+)?)\s+Stamina\b(?!\s*(?:Regen|Cost))",
                c,
                re.IGNORECASE,
            )
        ) and f"{m.group(1)}%" not in c:
            stats["Stamina"] = _clean_num(
                f"{stats.get('Stamina', 0) + _clean_num(m.group(1)):.2f}"
            )

        if m := re.search(r"(?<![+-])([+-]?\d+)\s+Wounds?\b", c, re.IGNORECASE):
            stats["Wounds"] = stats.get("Wounds", 0) + int(m.group(1))

        if m := re.search(
            r"(?:(?<![+-])([+-]?\d+)\s+Effective\s+Dodges?|number of Dodges[^.]*?by\s+(\d+))",
            c,
            re.IGNORECASE,
        ):
            stats["Effective Dodges"] = stats.get("Effective Dodges", 0) + int(
                m.group(1) or m.group(2)
            )

        if m := re.search(
            r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+(?:Radius\s+for\s+your\s+Coherency|Coherency\s+(?:Aura\s+)?radius)",
            c,
            re.IGNORECASE,
        ):
            base_r = float(base_stats.get("Coherency Radius (m)", 8))
            stats["Coherency Radius (m)"] = _clean_num(
                f"{base_r * float(m.group(1)) / 100:.2f}"
            )

        # Percentage stats
        matched_dmg = False
        for pat, label in pct_patterns:
            if m := re.search(pat, c, re.IGNORECASE):
                raw_num = next(g for g in m.groups() if g is not None)
                stats[label] = _clean_num(
                    f"{stats.get(label, 0) + _clean_num(raw_num):.2f}"
                )
                if "Damage" in label:
                    matched_dmg = True

        # Only match truly global Damage % (never "Damage vs/against/to <specific enemy>")
        if not matched_dmg and (
            m := re.search(
                r"(?<![+-])([+-]?\d+(?:\.\d+)?)%\s+(?:Base\s+)?Damage\b(?!\s*(?:Reduction|Resistance|Taken|vs\.?|against|to\b|on\b|from\b))",
                c,
                re.IGNORECASE,
            )
        ):
            stats["Damage %"] = _clean_num(
                f"{stats.get('Damage %', 0) + _clean_num(m.group(1)):.2f}"
            )

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--archetype",
        "-a",
        default="dauntless",
        help="Darktide archetype (dauntless, psyker, veteran, zealot, ogryn, adamant, broker, skitarius)",
    )
    parser.add_argument(
        "--repo",
        type=Path,
        help="Path to local clone of Aussiemon/Darktide-Source-Code",
    )
    parser.add_argument(
        "--tree", type=Path, help="Path to <archetype>_tree.lua (overrides --repo)"
    )
    parser.add_argument(
        "--talents", type=Path, help="Optional path to <archetype>_talents.lua"
    )
    parser.add_argument(
        "--settings", type=Path, help="Optional path to talent_settings_<archetype>.lua"
    )
    parser.add_argument(
        "--enhanced-desc",
        type=Path,
        help="Path to local clone of Darktide_Enhanced_Descriptions_BETA",
    )
    parser.add_argument(
        "--steam-guide",
        type=str,
        help="kuli Steam guide ID or 'auto' for icons, resolved tooltips & mechanics",
    )
    parser.add_argument(
        "--steam-guide-html", type=Path, help="Offline saved HTML of a kuli Steam guide"
    )
    parser.add_argument(
        "--steam-cookie-file",
        type=Path,
        help="File containing a Steam Cookie header (or set STEAM_COOKIE env var)",
    )
    parser.add_argument(
        "--refresh-guide",
        action="store_true",
        help="Ignore cached ./state/guide_<id>.html and re-fetch",
    )
    parser.add_argument(
        "--desc-source",
        choices=("enhanced", "steam"),
        help="Preferred description source when both are provided",
    )
    parser.add_argument(
        "--refresh-text",
        action="store_true",
        help="Overwrite existing descriptions/notes from --enhanced-desc / --steam-guide",
    )
    parser.add_argument(
        "--existing",
        type=Path,
        help="Existing preset JSON to preserve curated metadata & node order",
    )
    parser.add_argument(
        "--loc", type=Path, help="Optional English localization JSON ({loc_key: text})"
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("./dist"),
        help="Local output root (default: ./dist)",
    )
    parser.add_argument(
        "--out-file",
        type=str,
        help="Preset filename under <out-dir>/presets/ (default: <archetype>.json)",
    )
    parser.add_argument(
        "--preset-id",
        type=str,
        help="Short ID for build codes & local presets/index.json",
    )
    parser.add_argument("--title", type=str, help="Override preset title")
    parser.add_argument(
        "--download-icons",
        action="store_true",
        help="Download remote icon URLs into <out-dir>/icons/<archetype>/",
    )
    parser.add_argument(
        "--sync-havoc",
        action="store_true",
        help="Generate <out-dir>/presets/havoc.json from --repo and exit",
    )
    args = parser.parse_args()

    if args.sync_havoc:
        if args.repo is None:
            raise ValueError("--sync-havoc requires --repo <Darktide-Source-Code>")
        sync_havoc_json(args.repo, args.out_dir)
        return

    archetype = args.archetype.lower()
    tree_path, talent_files, settings_path = resolve_repo_paths(
        args.repo, archetype, args.tree, args.talents, args.settings
    )

    tree = parse_lua_table(tree_path.read_text(encoding="utf-8"))
    lua_nodes: list[dict[str, Any]] = tree["nodes"]

    existing_cfg: dict[str, Any] = {}
    existing_by_id: dict[str, dict[str, Any]] = {}
    existing_order: dict[str, int] = {}
    if args.existing and args.existing.exists():
        existing_cfg = json.loads(args.existing.read_text(encoding="utf-8"))
        for idx, n in enumerate(existing_cfg.get("nodes", [])):
            existing_by_id[n["id"]] = n
            existing_order[n["id"]] = idx

    loc_map: dict[str, str] = {}
    if args.loc and args.loc.exists():
        loc_map = json.loads(args.loc.read_text(encoding="utf-8"))

    ed_strings: dict[str, str] = {}
    ed_comment_names: dict[str, str] = {}
    if args.enhanced_desc and args.enhanced_desc.exists():
        ed_strings, ed_comment_names = load_enhanced_descriptions(
            args.enhanced_desc, archetype
        )
        print(
            f"Loaded {len(ed_strings)} strings & {len(ed_comment_names)} comment titles from Enhanced Descriptions."
        )

    steam_entries, steam_base_stats = load_steam_guide(
        args.steam_guide,
        args.steam_guide_html,
        archetype,
        cookie_file=args.steam_cookie_file,
        refresh=args.refresh_guide,
    )

    talent_meta = parse_talents_metadata(talent_files)
    settings_nums = (
        extract_numeric_settings(settings_path)
        if (settings_path and settings_path.exists())
        else {}
    )

    prefer_steam = args.desc_source == "steam" or (
        args.desc_source is None and bool(steam_entries)
    )

    widget_to_id, id_to_lua = assign_stable_node_ids(lua_nodes, set(existing_by_id))

    # Deduplicated undirected edges
    edge_set: set[tuple[str, str]] = set()
    adj: dict[str, set[str]] = {nid: set() for nid in id_to_lua}
    for ln in lua_nodes:
        src = widget_to_id[ln["widget_name"]]
        for field in ("parents", "children"):
            for target_w in ln.get(field) or []:
                dst = widget_to_id.get(target_w)
                if dst and dst != src:
                    a, b = sorted((src, dst))
                    edge_set.add((a, b))
                    adj[src].add(dst)
                    adj[dst].add(src)

    # Single-owner modifier mapping via BFS (ignores multi-parent shared bridge nodes)
    mod_owners: dict[str, set[str]] = {}
    for mod_type, owner_types in MODIFIER_PARENT_TYPES.items():
        for nid, ln in id_to_lua.items():
            if ln["type"] not in owner_types:
                continue
            q = deque([nid])
            seen = {nid}
            while q:
                cur = q.popleft()
                for nb in adj[cur]:
                    if nb not in seen and id_to_lua[nb]["type"] == mod_type:
                        seen.add(nb)
                        mod_owners.setdefault(nb, set()).add(nid)
                        q.append(nb)
    mod_owner = {
        nid: next(iter(owners))
        for nid, owners in mod_owners.items()
        if len(owners) == 1
    }

    def true_center(ln: dict[str, Any]) -> tuple[float, float]:
        half = LUA_NODE_SIZE.get(ln["type"], 80.0) / 2.0
        cx = round((float(ln["x"]) + half) * 2.0) / 2.0
        cy = round((float(ln["y"]) + half) * 2.0) / 2.0
        return cx, cy

    centers = {nid: true_center(ln) for nid, ln in id_to_lua.items()}
    min_x = min(c[0] for c in centers.values())
    min_y = min(c[1] for c in centers.values())

    exclusive_groups: dict[str, dict[str, Any]] = dict(
        existing_cfg.get("exclusiveGroups", {})
    )
    choice_max = max(
        (
            len(ln.get("choices") or [])
            for ln in lua_nodes
            if ln["type"] == "ability_choice"
        ),
        default=0,
    )
    if choice_max > 0 and "acts_of_faith" not in exclusive_groups:
        exclusive_groups["acts_of_faith"] = {
            "label": f"Ability Choice (Max {choice_max})",
            "max": choice_max,
        }

    base_stats = dict(steam_base_stats)
    for k, v in ARCHETYPE_CLASS_STATS.get(archetype, {}).items():
        base_stats.setdefault(k, v)
    base_stats.update(existing_cfg.get("baseStats", {}))
    if "Wounds" not in base_stats:
        base_stats["Wounds"] = 3 if archetype == "ogryn" else 2
    preferred_order = [
        "Health",
        "Toughness",
        "Wounds",
        "Stamina",
        "Crit Chance %",
        "Coherency Radius (m)",
    ]
    base_stats = {
        **{k: base_stats[k] for k in preferred_order if k in base_stats},
        **{k: v for k, v in base_stats.items() if k not in preferred_order},
    }

    out_nodes: list[dict[str, Any]] = []
    icon_jobs: list[tuple[str, str]] = []
    added_ids: list[str] = []
    moved_ids: list[str] = []
    matched_ed = 0
    matched_steam = 0
    used_steam_names: set[str] = set()
    resolved_steam_names: dict[str, str] = {}
    unmatched_meta: list[dict[str, Any]] = []
    node_by_id: dict[str, dict[str, Any]] = {}

    for nid, ln in id_to_lua.items():
        ltype = ln["type"]
        ntype = LUA_TYPE_MAP.get(ltype, "talent")
        prev = existing_by_id.get(nid)
        if prev is None:
            added_ids.append(nid)

        raw_talent = ln.get("talent") or nid
        tmeta = talent_meta.get(raw_talent, {})
        disp_key = tmeta.get("display_name", "")
        desc_key = tmeta.get("description", "")

        # Resolve English name
        loc_name = clean_loc_text(loc_map[disp_key]) if disp_key in loc_map else None
        ed_name = (
            clean_loc_text(ed_strings[disp_key]) if disp_key in ed_strings else None
        )
        cmt_name = match_ed_comment_name(desc_key, disp_key, ed_comment_names)
        fallback_name = (
            f"{archetype.title()} Start"
            if ltype == "start"
            else humanize_id(raw_talent, archetype)
        )

        prev_name = (prev or {}).get("name")
        prev_is_curated = bool(
            prev_name
            and not str((prev or {}).get("description", "")).startswith("[TODO:")
        )
        override_name = TALENT_NAME_OVERRIDES.get(raw_talent)
        fallback_name = (
            f"{archetype.title()} Start"
            if ltype == "start"
            else humanize_id(raw_talent, archetype)
        )
        name = (
            (prev_name if (prev_is_curated and not args.refresh_text) else None)
            or override_name
            or loc_name
            or ed_name
            or cmt_name
            or fallback_name
        )

        # Match kuli Steam guide entry by candidate names
        steam_hit = None
        for cand in (name, cmt_name, ed_name, loc_name, fallback_name):
            if cand and normalize_name(cand) in steam_entries:
                steam_hit = steam_entries[normalize_name(cand)]
                break
        if steam_hit:
            matched_steam += 1
            used_steam_names.add(steam_hit["name"])
            resolved_steam_names[nid] = steam_hit["name"]
            if not prev_is_curated and "/" not in steam_hit["name"]:
                name = steam_hit["name"]
        elif ltype != "start":
            unmatched_meta.append(
                {
                    "nid": nid,
                    "raw_talent": raw_talent,
                    "ntype": ntype,
                    "owner_id": mod_owner.get(nid),
                    "disp_key": disp_key,
                    "desc_key": desc_key,
                    "tmeta": tmeta,
                    "ed_desc": None,
                    "prev_is_curated": prev_is_curated,
                }
            )

        # Resolve Enhanced Descriptions text
        ed_desc = None
        if desc_key in ed_strings:
            matched_ed += 1
            ed_desc = clean_loc_text(
                resolve_placeholders(
                    ed_strings[desc_key], tmeta, settings_nums, archetype
                )
            )
        loc_desc = (
            clean_loc_text(
                resolve_placeholders(loc_map[desc_key], tmeta, settings_nums, archetype)
            )
            if desc_key in loc_map
            else None
        )
        steam_desc = (
            steam_hit["tooltip"] if (steam_hit and steam_hit.get("tooltip")) else None
        )

        cx, cy = centers[nid]
        new_x = round((cx - min_x) * COORD_SCALE / CELL_W, 2)
        new_y = round((cy - min_y) * COORD_SCALE / CELL_H, 2)
        if prev and (prev.get("x") != new_x or prev.get("y") != new_y):
            moved_ids.append(nid)

        node: dict[str, Any] = {
            "id": nid,
            "name": name,
            "type": ntype,
            "x": new_x,
            "y": new_y,
        }

        preview_img = (
            steam_entries.get("__guide_preview__", {}).get("img")
            if ltype == "start"
            else None
        )
        img_val = (
            (prev or {}).get("img")
            or (steam_hit["img"] if steam_hit and steam_hit.get("img") else None)
            or preview_img
        )
        if img_val:
            node["img"] = img_val
            if args.download_icons and str(img_val).startswith(("http://", "https://")):
                icon_jobs.append((nid, img_val))
        if prev and prev.get("icon"):
            node["icon"] = prev["icon"]

        if ltype == "start":
            node["cost"] = 0
            node["isRoot"] = True
            node["autoActive"] = True
        else:
            cost = int(ln.get("cost", 1))
            if cost != 1:
                node["cost"] = cost
            max_pts = int(ln.get("max_points", 1))
            if max_pts != 1:
                node["maxRank"] = max_pts

        reqs = ln.get("requirements") or {}
        if ltype == "ability_choice":
            node["exclusiveGroup"] = "acts_of_faith"
        elif reqs.get("exclusive_group"):
            eg = str(reqs["exclusive_group"])
            node["exclusiveGroup"] = eg
            if eg not in exclusive_groups:
                exclusive_groups[eg] = {
                    "label": f"{eg.replace('_', ' ').title()} (Max 1)",
                    "max": 1,
                }

        min_spent = int(reqs.get("min_points_spent") or 0)
        if min_spent > 0:
            node["minPointsSpent"] = min_spent

        req_all: list[str] = []
        if reqs.get("all_parents_chosen"):
            req_all = [
                widget_to_id[p] for p in (ln.get("parents") or []) if p in widget_to_id
            ]
        elif ltype in MODIFIER_PARENT_TYPES and nid in mod_owner:
            req_all = [mod_owner[nid]]
        if req_all:
            node["requiresAll"] = sorted(set(req_all))

        if prev and prev.get("incompatibleWith"):
            kept_incompat = [x for x in prev["incompatibleWith"] if x in id_to_lua]
            if kept_incompat:
                node["incompatibleWith"] = kept_incompat
        prev_desc = (prev or {}).get("description")
        has_good_prev_desc = bool(prev_desc and not str(prev_desc).startswith("[TODO:"))
        if has_good_prev_desc and not args.refresh_text:
            desc = prev_desc
        elif prefer_steam:
            desc = (
                steam_desc
                or ed_desc
                or loc_desc
                or f"[TODO: Add tooltip for {raw_talent}]"
            )
        else:
            desc = (
                ed_desc
                or steam_desc
                or loc_desc
                or f"[TODO: Add tooltip for {raw_talent}]"
            )
        if ltype == "start" and str(desc).startswith("[TODO:"):
            desc = f"Starting node for {archetype.title()}."
        node["description"] = desc

        prev_stats = (prev or {}).get("stats")
        auto_stats = extract_passive_stats(raw_talent, ntype, str(desc), base_stats)
        final_stats = (
            prev_stats
            if (prev_stats and not args.refresh_text)
            else (auto_stats or prev_stats)
        )
        if final_stats:
            node["stats"] = final_stats

        prev_notes = (prev or {}).get("notes")
        if prev_notes and not args.refresh_text:
            node["notes"] = prev_notes
        elif steam_hit and steam_hit.get("notes"):
            node["notes"] = steam_hit["notes"]
        elif prev is None and desc_key and str(desc).startswith("[TODO:"):
            node["notes"] = f"Loc key: {desc_key}"

        if not steam_hit and unmatched_meta and unmatched_meta[-1]["nid"] == nid:
            unmatched_meta[-1]["ed_desc"] = ed_desc
        node_by_id[nid] = node
        out_nodes.append(node)

    # Pass 2: fuzzy-match remaining unmatched nodes against unused Steam guide entries
    if steam_entries and unmatched_meta:
        fuzzy_hits = fuzzy_match_steam_entries(
            unmatched_meta,
            resolved_steam_names,
            steam_entries,
            used_steam_names,
            settings_nums,
            archetype,
        )
        if fuzzy_hits:
            print(f"Fuzzy-matched {len(fuzzy_hits)} node(s) to Steam guide:")
        meta_by_id = {u["nid"]: u for u in unmatched_meta}
        for nid, (entry, _score, reason) in fuzzy_hits.items():
            matched_steam += 1
            node = node_by_id[nid]
            um = meta_by_id[nid]
            clean_title = entry["name"].split("/", 1)[0].strip()
            if not um["prev_is_curated"] or args.refresh_text:
                node["name"] = clean_title
            if entry.get("img") and not node.get("img"):
                node["img"] = entry["img"]
                if args.download_icons and entry["img"].startswith(
                    ("http://", "https://")
                ):
                    icon_jobs.append((nid, entry["img"]))
            if entry.get("tooltip") and (
                prefer_steam or str(node.get("description", "")).startswith("[TODO:")
            ):
                node["description"] = entry["tooltip"]
            if entry.get("notes") and (
                args.refresh_text
                or not node.get("notes")
                or str(node.get("notes", "")).startswith("Loc key:")
            ):
                node["notes"] = entry["notes"]
            auto_stats = extract_passive_stats(
                um["raw_talent"],
                um["ntype"],
                str(node.get("description", "")),
                base_stats,
            )
            if auto_stats:
                node["stats"] = auto_stats
            print(f"  {nid} -> {clean_title} ({reason})")

    # Preserve existing node order so shared build codes stay valid
    type_order = {
        "hub": 0,
        "act": 1,
        "blitz": 1,
        "aura": 1,
        "ability": 1,
        "subnode": 2,
        "talent": 3,
        "stat": 3,
        "keystone": 4,
        "keystone_mod": 5,
    }
    out_nodes.sort(
        key=lambda n: (
            0 if n["id"] in existing_order else 1,
            existing_order.get(n["id"], 0),
            type_order.get(n["type"], 9),
            n["y"],
            n["x"],
            n["id"],
        )
    )

    if args.download_icons and icon_jobs:
        rel_prefix = f"icons/{archetype}"
        icons_dir = args.out_dir / rel_prefix
        icons_dir.mkdir(parents=True, exist_ok=True)
        local_map: dict[str, str] = {}
        failed = 0
        with ThreadPoolExecutor(max_workers=12) as pool:
            futs = [
                pool.submit(download_icon, nid, url, icons_dir, rel_prefix)
                for nid, url in icon_jobs
            ]
            for fut in as_completed(futs):
                try:
                    nid, rel = fut.result()
                    local_map[nid] = rel
                except Exception as exc:  # noqa: BLE001
                    failed += 1
                    print(f"Warning: icon download failed ({exc})")
        for n in out_nodes:
            if n["id"] in local_map:
                n["img"] = local_map[n["id"]]
        print(
            f"Icons saved locally: {len(local_map)}/{len(icon_jobs)} (failed: {failed})"
        )

    out_edges = [list(e) for e in sorted(edge_set)]
    out_filename = args.out_file or (
        args.existing.name if args.existing else f"{archetype}.json"
    )
    display_arch = ARCHETYPE_DISPLAY_NAMES.get(archetype, archetype.title())
    title = args.title or existing_cfg.get("title") or f"Darktide — {display_arch}"
    subtitle = (
        existing_cfg.get("subtitle")
        or f"Synced from {tree_path.name} (layout v{tree.get('version', '?')})"
    )

    final_cfg = {
        "title": title,
        "subtitle": subtitle,
        "maxPoints": int(tree.get("node_points", existing_cfg.get("maxPoints", 30))),
        "baseStats": base_stats,
        "exclusiveGroups": exclusive_groups,
        "nodes": out_nodes,
        "edges": out_edges,
    }

    if existing_cfg.get("loadoutSlots"):
        final_cfg["loadoutSlots"] = existing_cfg["loadoutSlots"]

    presets_dir = args.out_dir / "presets"
    presets_dir.mkdir(parents=True, exist_ok=True)
    out_path = presets_dir / out_filename
    out_path.write_text(
        json.dumps(final_cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    if args.preset_id:
        idx_path = presets_dir / "index.json"
        idx_list: list[dict[str, str]] = (
            json.loads(idx_path.read_text(encoding="utf-8"))
            if idx_path.exists()
            else []
        )
        entry = {"id": args.preset_id, "name": title, "file": out_filename}
        pos = next(
            (i for i, e in enumerate(idx_list) if e.get("id") == args.preset_id), None
        )
        if pos is None:
            idx_list.append(entry)
        else:
            idx_list[pos] = entry
        idx_path.write_text(
            json.dumps(idx_list, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    removed_ids = sorted(set(existing_by_id) - set(id_to_lua))
    old_edges = {tuple(sorted(e)) for e in existing_cfg.get("edges", [])}
    print(f"Wrote {len(out_nodes)} nodes, {len(out_edges)} edges -> {out_path}")
    print(f"Matched descriptions: Enhanced={matched_ed}, SteamGuide={matched_steam}")
    missing_nodes = [
        n for n in out_nodes if str(n.get("description", "")).startswith("[TODO:")
    ]
    if missing_nodes:
        print(
            f"Unmatched nodes ({len(missing_nodes)}) — add to TALENT_NAME_OVERRIDES if needed:"
        )
        for mn in missing_nodes:
            print(f'    "{mn["id"]}": "",  # {mn.get("notes", "")}')
    if existing_by_id:
        print(
            f"Topology diff: +{len(added_ids)} added, -{len(removed_ids)} removed, ~{len(moved_ids)} moved "
            f"| edges +{len(edge_set - old_edges)}/-{len(old_edges - edge_set)}"
        )
        if added_ids:
            print("  Added nodes:", ", ".join(added_ids))
        if removed_ids:
            print("  Removed nodes:", ", ".join(removed_ids))

    if settings_path and settings_path.exists():
        new_vals = extract_numeric_settings(settings_path)
        state_dir = Path("./state")
        state_dir.mkdir(exist_ok=True)
        snap_path = state_dir / f"{archetype}_settings_snapshot.json"
        if snap_path.exists():
            old_vals: dict[str, int | float] = json.loads(
                snap_path.read_text(encoding="utf-8")
            )
            changed = [
                (k, old_vals.get(k), new_vals.get(k))
                for k in sorted(set(old_vals) | set(new_vals))
                if old_vals.get(k) != new_vals.get(k)
            ]
            if changed:
                print(f"Balance/settings changes ({len(changed)}):")
                for k, ov, nv in changed:
                    print(f"  {k}: {ov} -> {nv}")
            else:
                print("Balance/settings diff: no numeric changes.")
        else:
            print(
                f"Saved baseline tuning snapshot ({len(new_vals)} values) -> {snap_path}"
            )
        snap_path.write_text(
            json.dumps(new_vals, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
