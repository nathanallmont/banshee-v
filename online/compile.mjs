// Compiles the engine, and the part of Python's library it uses, with the Pyodide that will run
// them; then plays the test bots with the result. studio_build.py runs it: node compile.mjs <folder>.
import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const folder = process.argv[2];
const home = join(folder, "pyodide");
const { loadPyodide } = await import(pathToFileURL(join(home, "pyodide.mjs")).href);

const bytes = async (path) => new Uint8Array(await readFile(path)); // Pyodide refuses Node's own kind.

async function up(engine, stdLibURL) {
  const python = await loadPyodide({ indexURL: home, ...(stdLibURL ? { stdLibURL } : {}) });
  python.unpackArchive(await bytes(join(folder, engine)), "zip");
  python.pyimport("studio_host").StudioHost();
  return python;
}
async function play(python) {
  python.FS.writeFile("same.py", await bytes(join(import.meta.dirname, "same.py")));
  python.globals.set("cases", await readFile(join(folder, "cases.json"), "utf8"));
  python.globals.set("starts", python.toPy(JSON.parse(await readFile(join(folder, "starts.json"), "utf8"))));
  return python.runPythonAsync(`
import json, sys
sys.path.insert(0, ".")
import same
json.dumps([json.loads(await same.play(cases, start)) for start in starts])`);
}

const whole = await up("source.zip");
whole.FS.writeFile("library.zip", await bytes(join(home, "python_stdlib.zip")));
whole.FS.writeFile("source.zip", await bytes(join(folder, "source.zip")));
whole.runPython(`
import sys, zipfile
used = set(sys.modules)  # Before this script's own imports below.
from importlib._bootstrap_external import _code_to_timestamp_pyc
ALWAYS = {"encodings.ascii", "encodings.latin_1", "encodings.idna", "traceback", "linecache"}

def pack(source, to, keep):
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(to, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as new:
        for name in sorted(old.namelist()):
            if not name.endswith(".py"):
                continue
            module = name[:-3].replace("/", ".").removesuffix(".__init__")
            if keep and module not in keep:
                continue
            code = compile(old.read(name), name, "exec", dont_inherit=True, optimize=2)
            entry = zipfile.ZipInfo(name + "c", (1980, 1, 1, 0, 0, 0))  # The same file every time.
            entry.compress_type = zipfile.ZIP_DEFLATED
            new.writestr(entry, bytes(_code_to_timestamp_pyc(code, 0, 0)))

pack("library.zip", "python.zip", used | ALWAYS)
pack("source.zip", "engine.zip", None)`);
for (const file of ["python.zip", "engine.zip"]) await writeFile(join(folder, file), whole.FS.readFile(file));

const small = await up("engine.zip", join(folder, "python.zip"));
await writeFile(join(folder, "browser.json"), await play(small));
