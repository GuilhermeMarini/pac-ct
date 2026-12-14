"""
Launcher for PAC CT -- Protection, Automation & Control Commissioning Toolkit.

Project layout (a summary; the full map is in the README):
    pac-ct/
    +-- app.py                  <-- you are here (launcher + venv bootstrap)
    +-- config/config.ini       (the relay's IP and passwords; NOT versioned,
    |                            seeded from the .example on first boot)
    +-- src/pacct/              (this application's own code)
    |   +-- paths.py            (path constants -- always resolve from here)
    |   +-- core/               (what talks to a relay: relay_conn, TARGET)
    |   +-- library/            (the project's files: platform, not a tool --
    |   |                        every screen reads it, it reads no screen)
    |   +-- cli/runner.py       (CLI mode: polling in the terminal)
    |   +-- web/
    |       +-- dashboard.py    (the home + main(): mounts the tools)
    |       +-- mount.py        (ONE server, routed by path prefix)
    |       +-- session.py      (per-visitor session, cookie `selsid`)
    |       +-- rdb_write.py    (the only place that writes bytes into an RDB)
    |       +-- files/          (Arquivos do Projeto: the only screen with an
    |       |                    upload; the library itself is above)
    |       +-- glv/ dnp_map/ vb_updater/ vlan_mapper/ gle_exporter/
    |       +-- settings_compare/  themes/  progress.py
    +-- data/                   (overlay for user-supplied model data; starts
    |                            out absent, see paths.py)
    +-- tests/                  (pytest)
    +-- cache/                  (runtime: FID cache, content-addressed RDB
    |                            cache, sessions)
    +-- samples/  docs/         (examples; documentation)
    +-- selprotopy/             (vendored, patched MIT library -- do not edit)

The file formats live in two libraries extracted from this project, not here:
`sellib` (RDB, SET_*.TXT, DNP maps, GLE, SELOGIC, IEC 61850 SCL, and the
per-model registries) and `cfbwrite` (the Compound File writer).

The tools do NOT come up one at a time: `mount.py` puts them all on the same
port, each under its own prefix (`/glv/`, `/vb-updater/`, `/dnp-map/`, ...).

Modes:
    python3 app.py                        # GLV CLI (polling in the terminal)
    python3 app.py --web                  # PAC CT web (the tool menu)
    python3 app.py --web --port 9000      # a custom port
    python3 app.py --config other.ini     # another configuration file
    python3 app.py --skip-install         # skip the dependency check
    python3 app.py --no-venv              # do not use a virtualenv

Distribution (docs/MIGRATION.md Phase 5, `src/pacct/update.py`):
    python3 app.py --versao               # print the version and exit
    python3 app.py --offline              # install from vendor/, never an index
    python3 app.py --instalar             # first install of an unzipped bundle
    python3 app.py --atualizar            # check GitHub Releases, then update
    python3 app.py --reverter             # point `current` back one version
"""

import argparse
import importlib
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# The package lives in `src/pacct/`; the vendored `selprotopy` stays at the
# root. Both have to go on sys.path, and they have been different directories
# since the project moved to the `src/` layout.
SRC_DIR = ROOT / "src"
REQ_FILE = ROOT / "requirements.txt"

# The offline bundle's wheels. Absent in a clone, which is the normal state:
# `--offline` is what a substation install uses, and it says so when it is not
# there rather than quietly falling back to an index that cannot be reached.
VENDOR_DIR = ROOT / "vendor"

VENV_DIR = ROOT / ".venv"
if os.name == "nt":
    VENV_PYTHON = VENV_DIR / "Scripts" / "python.exe"
else:
    VENV_PYTHON = VENV_DIR / "bin" / "python"

# pip package name -> the module you can actually import
IMPORT_NAMES = {
    "pyserial": "serial",
    "telnetlib3": "telnetlib3",
    # The distribution is `SELlib`, the package `sellib`. Without this line
    # `import SELlib` fails on every installed tree and every boot runs pip.
    "SELlib": "sellib",
}


# -----------------------------------------------------------------------------
# Virtualenv bootstrap
# -----------------------------------------------------------------------------

def is_inside_target_venv() -> bool:
    # Compare PREFIXES, never the executables. `.venv/bin/python` is a
    # symlink back to the base interpreter, so `VENV_PYTHON.resolve()` gives
    # `/usr/bin/pythonX.Y` -- exactly what `sys.executable` resolves to when
    # running OUTSIDE the venv. The comparison was therefore True outside it,
    # the app skipped the relaunch and tried to install the dependencies into
    # the system Python, where PEP 668 refuses and the boot dies. `sys.prefix`
    # points at the venv when you are inside one and at the base when you are
    # not, which is precisely the question being asked.
    try:
        return Path(sys.prefix).resolve() == VENV_DIR.resolve()
    except OSError:
        return False


def create_venv() -> bool:
    if VENV_PYTHON.exists():
        return True
    print(f"[INFO] Criando virtualenv em {VENV_DIR}...")
    try:
        subprocess.check_call(
            [sys.executable, "-m", "venv", str(VENV_DIR)],
            stderr=subprocess.STDOUT,
        )
        subprocess.check_call(
            [str(VENV_PYTHON), "-m", "pip", "install", "--quiet", "--upgrade", "pip"]
        )
        return True
    except subprocess.CalledProcessError:
        import shutil
        if VENV_DIR.exists():
            shutil.rmtree(VENV_DIR, ignore_errors=True)
        print("[AVISO] Nao foi possivel criar virtualenv.")
        print("[AVISO] Para venv completo, instale: sudo apt install python3.12-venv")
        print("[AVISO] Continuando com --break-system-packages.")
        return False


def relaunch_in_venv() -> None:
    print(f"[INFO] Re-executando dentro do venv ({VENV_PYTHON})...")
    args = [str(VENV_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]]
    # On Windows, os.execv builds the command line by joining the arguments
    # with spaces and NO quoting. If the project sits in a path containing a
    # space ("06 - Ferramentas"), the child Python receives the pieces as
    # separate arguments -- and a bare "-" token means "read the script from
    # stdin", which opens the REPL instead of running the app. subprocess
    # takes a list and quotes it correctly, so that is what we use here.
    if os.name == "nt":
        try:
            sys.exit(subprocess.call(args))
        except KeyboardInterrupt:
            # Ctrl+C reaches both processes; the child has already handled
            # it and exited.
            sys.exit(130)
    os.execv(str(VENV_PYTHON), args)


# -----------------------------------------------------------------------------
# Dependencias
# -----------------------------------------------------------------------------

def parse_requirements(req_file: Path) -> list[str]:
    if not req_file.is_file():
        return []
    pkgs = []
    for raw in req_file.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        # A PEP 508 direct reference (`name @ git+https://...`): the package
        # name is what comes BEFORE the '@'. Without this line the "package"
        # would be the whole URL, `missing_packages` could never import it, and
        # `pip install -r` would run -- re-cloning the repository -- on every
        # boot.
        name = line.split(" @ ", 1)[0].strip() if " @ " in line else line
        for sep in ("==", ">=", "<=", "~=", ">", "<", "!="):
            if sep in name:
                name = name.split(sep, 1)[0]
                break
        pkgs.append(name.strip())
    return pkgs


def missing_packages(pkgs: list[str]) -> list[str]:
    missing = []
    for pkg in pkgs:
        module = IMPORT_NAMES.get(pkg, pkg).replace("-", "_")
        try:
            importlib.import_module(module)
        except ImportError:
            missing.append(pkg)
    return missing


def install_requirements(allow_break: bool = False,
                         upgrade: bool = False,
                         offline: bool = False) -> None:
    """Install what is missing -- or, with `upgrade`, pull the newer versions.

    A normal boot runs pip only when a package fails to IMPORT. That is what
    keeps `--web` usable in a substation with no internet: a version check on
    every boot would make pip fail without a network, and the launcher exits on
    pip's error. Updating is an explicit request (`--atualizar-deps`), and
    there `--pre` earns its place: py61850 is published as a pre-release while
    0.2.0 final does not exist (see requirements.txt).
    """
    if not REQ_FILE.is_file():
        print(f"[AVISO] requirements.txt nao encontrado em {REQ_FILE}")
        return
    pkgs = parse_requirements(REQ_FILE)
    missing = missing_packages(pkgs)
    if not missing and not upgrade:
        print("[OK] Todas as dependencias ja estao instaladas.")
        return
    if upgrade:
        print("[INFO] Atualizando dependencias (inclusive pre-releases)...")
    else:
        print(f"[INFO] Instalando dependencias ausentes: {', '.join(missing)}")
    cmd = [sys.executable, "-m", "pip", "install", "-r", str(REQ_FILE)]
    if offline:
        # The offline bundle carries a wheel for every dependency, so the
        # install must never reach for an index: `--no-index` turns "no
        # network" from a silent 30-second stall into an immediate, readable
        # failure naming the wheel that is missing.
        if not VENDOR_DIR.is_dir():
            sys.exit(f"[ERRO] --offline pedido mas {VENDOR_DIR} nao existe. "
                     f"Este e' um clone do repositorio, nao um pacote offline.")
        cmd.extend(["--no-index", "--find-links", str(VENDOR_DIR)])
    elif upgrade:
        cmd.extend(["--pre", "--upgrade"])
    if allow_break:
        cmd.append("--break-system-packages")
    try:
        subprocess.check_call(cmd)
    except subprocess.CalledProcessError as exc:
        if offline:
            sys.exit(
                f"[ERRO] Falha ao instalar de {VENDOR_DIR} (codigo "
                f"{exc.returncode}).\n"
                f"       Falta algum wheel para este sistema. Confira se o "
                f"pacote e' o do seu sistema\n"
                f"       (pac-ct-<versao>-win_amd64.zip no Windows) ou, com "
                f"internet, tente:\n"
                f"           python app.py --web --online")
        sys.exit(f"[ERRO] Falha ao instalar dependencias (codigo {exc.returncode}).")


# -----------------------------------------------------------------------------
# Execucao
# -----------------------------------------------------------------------------

def _ensure_import_path() -> None:
    """`src/` para o `pacct`, a raiz para o `selprotopy` vendorizado."""
    for d in (SRC_DIR, ROOT):
        if str(d) not in sys.path:
            sys.path.insert(0, str(d))


def _explain_import_failure(exc: ModuleNotFoundError) -> str:
    """Turn a ModuleNotFoundError into something worth reading.

    A traceback ending in `No module named 'pacct'` tells a commissioning
    engineer nothing about what to do, and the two causes need opposite
    answers: an incomplete unzip is a broken copy, a missing `sellib` is
    dependencies that were never installed. The distinction is on disk, so it
    costs one `is_file()` to say which.
    """
    missing = exc.name or "?"
    if not (SRC_DIR / "pacct" / "__init__.py").is_file():
        return (
            f"[ERRO] Nao achei o codigo do PAC CT em {SRC_DIR}.\n"
            f"       Esta copia esta incompleta: faltou descompactar o pacote "
            f"inteiro.\n"
            f"       Descompacte o .zip de novo (a pasta tem que ter `src`, "
            f"`vendor` e `app.py`)."
        )
    if missing in ("pacct", "selprotopy"):
        return (f"[ERRO] Nao consegui importar `{missing}` a partir de "
                f"{SRC_DIR}.\n"
                f"       O arquivo existe, entao o problema e' de permissao "
                f"ou de copia parcial.")
    hint = (f"           python app.py --web --offline    "
            f"(usa os wheels de {VENDOR_DIR.name}/)"
            if VENDOR_DIR.is_dir() else
            "           python app.py --web              "
            "(instala as dependencias)")
    return (
        f"[ERRO] Falta a dependencia `{missing}`.\n"
        f"       As dependencias ainda nao foram instaladas neste "
        f"computador. Rode:\n"
        f"{hint}\n"
        f"       (`--skip-install` pula justamente essa instalacao.)"
    )


def run_cli(extra_args: list[str]) -> None:
    _ensure_import_path()
    sys.argv = ["pacct.cli.runner", *extra_args]
    print("[INFO] Iniciando CLI (pacct.cli.runner)...")
    print("-" * 60)
    try:
        from pacct.cli.runner import main as cli_main
    except ModuleNotFoundError as exc:
        sys.exit(_explain_import_failure(exc))
    cli_main()


def run_web(extra_args: list[str], port: int) -> None:
    _ensure_import_path()
    sys.argv = ["pacct.web.dashboard", *extra_args, "--port", str(port)]
    print(f"[INFO] Iniciando dashboard web na porta {port}...")
    print(f"[INFO] Abra http://localhost:{port}/ no navegador")
    print("-" * 60)
    try:
        from pacct.web.dashboard import main as web_main
    except ModuleNotFoundError as exc:
        sys.exit(_explain_import_failure(exc))
    web_main()


# -----------------------------------------------------------------------------
# Distribuicao (Fase 5): instalar, atualizar, reverter
# -----------------------------------------------------------------------------

def read_version_file() -> str:
    """`VERSION`, read straight from disk.

    `--versao` deliberately does not import `pacct`: importing the package
    configures `sellib`, so asking a bundle what version it is would require
    its dependencies to be installed. Printing a version must work on a broken
    install -- that is usually when somebody asks.
    """
    f = ROOT / "VERSION"
    return f.read_text(encoding="utf-8").strip() if f.is_file() else "0.0.0+unknown"


def run_install() -> None:
    """First install of an unzipped bundle: venv, userdata/, current, launcher.

    The venv is already built by this point -- the bootstrap at the top of
    `main()` created `versions/<v>/.venv` and installed into it from `vendor/`,
    which is exactly the venv this version needs. So `install_here` is told not
    to build one.
    """
    _ensure_import_path()
    try:
        from pacct.update import UpdateError, install_here
    except ModuleNotFoundError as exc:
        sys.exit(_explain_import_failure(exc))
    try:
        layout = install_here(ROOT, build=False)
    except UpdateError as exc:
        sys.exit(f"[ERRO] {exc}")
    print(f"[OK] Instalado: {layout.current} -> {ROOT}")
    print(f"[OK] Dados do usuario: {layout.userdata} (nunca tocados por uma "
          f"atualizacao)")
    print(f"[OK] Para rodar: {layout.launcher}")


def run_check(timeout: float = 3.0) -> int:
    """Only look: is there a newer release? Downloads and changes nothing.

    Its own command, and not `--atualizar` answered with "no", because the
    launcher's menu offers checking and updating as two decisions -- and
    because this is the one that can run unattended, when the engineer turns
    on the auto-check. That is why the timeout is short and why every failure
    is a printed line: a substation has no route to GitHub, and the menu has
    to appear anyway.

    Returns 0 when there is nothing new or the question could not be asked,
    and 10 when a newer version exists, so the launcher can mark the menu
    without parsing the text.
    """
    _ensure_import_path()
    try:
        from pacct.update import (
            UpdateError,
            check_latest,
            unsupported_python,
            update_available,
        )
    except ModuleNotFoundError as exc:
        sys.exit(_explain_import_failure(exc))
    current = read_version_file()
    try:
        release = check_latest(timeout=timeout)
    except UpdateError as exc:
        print(f"[--] {exc}")
        return 0
    if not update_available(release, current):
        # The interpreter refusal is NOT "you are up to date", and saying so
        # would send the engineer to run `--verificar` again tomorrow.
        blocked = unsupported_python(release)
        if blocked:
            print(f"[!!] {blocked}")
            return 0
        print(f"[OK] Ja' esta na versao mais nova ({current}).")
        return 0
    print(f"[!!] Ha' uma versao nova: {release.version} (esta: {current}).")
    print("     Rode a opcao 'Atualizar' do menu, ou `--atualizar`.")
    return 10


def run_install_into(dest: str) -> None:
    """Install a copy of this unpacked bundle into another folder.

    The launcher's "Instalar em %LOCALAPPDATA%\\PAC-CT": the engineer
    unpacked the zip wherever the browser put it, and wants the program to
    live somewhere permanent without moving what they downloaded.
    """
    _ensure_import_path()
    try:
        from pacct.update import UpdateError, install_into
    except ModuleNotFoundError as exc:
        sys.exit(_explain_import_failure(exc))
    try:
        layout = install_into(Path(dest), ROOT)
    except UpdateError as exc:
        sys.exit(f"[ERRO] {exc}")
    print(f"[OK] Instalado em {layout.root}")
    print(f"[OK] Dados do usuario: {layout.userdata} (nunca tocados por uma "
          f"atualizacao)")
    print(f"[OK] Para rodar: {layout.launcher}")


def run_update(assume_yes: bool = False) -> None:
    """Rule 1: this is a command somebody typed, never part of booting."""
    _ensure_import_path()
    from pacct.update import (
        Layout,
        UpdateError,
        check_latest,
        fetch_notes,
        install_kind,
        perform_portable_update,
        perform_update,
        restart,
        unsupported_python,
        update_available,
    )
    current = read_version_file()
    kind = install_kind(ROOT)
    if kind == "checkout":
        sys.exit("[ERRO] Esta e' uma copia de desenvolvimento (um clone git). "
                 "A atualizacao automatica nao mexe num clone -- aqui, use "
                 "git.")
    layout = Layout.detect(ROOT)
    try:
        release = check_latest()
    except UpdateError as exc:
        sys.exit(f"[ERRO] {exc}")

    if not update_available(release, current):
        blocked = unsupported_python(release)
        if blocked:
            sys.exit(f"[ERRO] {blocked}")
        print(f"[OK] Versao {current} e' a mais nova publicada "
              f"({release.tag or 'sem release'}). Nada a fazer.")
        return
    print(f"[INFO] Disponivel: {release.version} (voce tem {current})")
    # Best effort, and on the side of the road: the notes are the one thing
    # still read from the REST API, so a spent hourly limit costs the notes
    # and never the update.
    notes = fetch_notes().strip()
    if notes:
        print("-" * 60)
        print(notes[:2000])
        print("-" * 60)
    if kind == "portable":
        print("[INFO] Pasta portatil: a atualizacao troca o codigo aqui mesmo "
              "e mantem\n"
              "       config.ini, cache/, rdbs/ e data/ exatamente como estao.")
    if not assume_yes:
        answer = input("Atualizar agora? [s/N] ").strip().lower()
        if answer not in ("s", "sim", "y", "yes"):
            print("[INFO] Nada foi alterado.")
            return

    if kind == "portable" or layout is None:
        try:
            perform_portable_update(ROOT, release)
        except UpdateError as exc:
            sys.exit(f"[ERRO] {exc}")
        print(f"[OK] Atualizado para {release.version} nesta pasta. Seus dados "
              f"continuam onde estavam.")
        print("[INFO] Rode de novo para subir a versao nova.")
        return

    try:
        target = perform_update(layout, release)
    except UpdateError as exc:
        sys.exit(f"[ERRO] {exc}")
    print(f"[OK] {target} instalado e `current` apontado para ele.")
    restart(layout, ["--web"])


def run_rollback() -> None:
    _ensure_import_path()
    from pacct.update import (
        Layout,
        UpdateError,
        install_kind,
        rollback,
        rollback_portable,
    )
    kind = install_kind(ROOT)
    if kind == "checkout":
        sys.exit("[ERRO] Esta e' uma copia de desenvolvimento (um clone git); "
                 "nao ha' o que reverter aqui.")
    if kind == "portable":
        try:
            back = rollback_portable(ROOT)
        except UpdateError as exc:
            sys.exit(f"[ERRO] {exc}")
        print(f"[OK] Pasta revertida para {back}.")
        return
    layout = Layout.detect(ROOT)
    if layout is None:             # install_kind said "versioned"
        # Not an `assert`: `python -O` strips those, and the next line would
        # raise AttributeError on None instead of saying anything useful.
        sys.exit("[ERRO] Nao consegui localizar o layout versionado a partir "
                 f"de {ROOT}.")
    try:
        target = rollback(layout)
    except UpdateError as exc:
        sys.exit(f"[ERRO] {exc}")
    print(f"[OK] `current` agora aponta para {target}.")


def build_parser() -> argparse.ArgumentParser:
    """The CLI, as its own function so the flags can be read without running.

    The Windows launcher is a menu over these flags and the suite cannot run a
    `.cmd`, so what the menu means has to be assertable from here.
    """
    parser = argparse.ArgumentParser(
        description="Launcher do PAC CT (venv + dependencias + CLI/dashboard)"
    )
    parser.add_argument("--skip-install", action="store_true",
                        help="Nao verifica/instala dependencias")
    parser.add_argument("--atualizar-deps", "--update-deps", dest="update_deps",
                        action="store_true",
                        help="Puxa as versoes novas das dependencias "
                             "(inclusive pre-releases) e sai")
    parser.add_argument("--no-venv", action="store_true",
                        help="Nao usa virtualenv (--break-system-packages)")
    parser.add_argument("--config",
                        help="Caminho para um config.ini alternativo")
    parser.add_argument("--web", action="store_true",
                        help="Roda dashboard web (em vez do CLI)")
    parser.add_argument("--port", type=int, default=8765,
                        help="Porta do dashboard web (default 8765)")
    parser.add_argument("--offline", action="store_true",
                        help="Instala as dependencias so' de vendor/ "
                             "(automatico quando vendor/ existe)")
    parser.add_argument("--online", action="store_true",
                        help="Ignora vendor/ e busca as dependencias num "
                             "indice (precisa de internet)")
    parser.add_argument("--versao", "--version", dest="show_version",
                        action="store_true",
                        help="Mostra a versao e sai")
    parser.add_argument("--instalar", action="store_true",
                        help="Primeira instalacao de um pacote descompactado "
                             "em PAC-CT/versions/<versao>/")
    parser.add_argument("--atualizar", action="store_true",
                        help="Consulta as releases publicas e atualiza (precisa "
                             "de internet; nunca acontece sozinho)")
    parser.add_argument("--sim", "--yes", dest="assume_yes", action="store_true",
                        help="Nao pergunta antes de atualizar")
    parser.add_argument("--reverter", action="store_true",
                        help="Aponta `current` para a versao anterior")
    parser.add_argument("--verificar", "--check", dest="verificar",
                        action="store_true",
                        help="So VERIFICA se ha versao nova; nao baixa nada")
    parser.add_argument("--instalar-em", dest="instalar_em", metavar="PASTA",
                        help="Instala uma copia deste pacote na PASTA dada "
                             "(ex.: %%LOCALAPPDATA%%\\PAC-CT)")
    return parser


def main() -> None:
    parser = build_parser()
    args, unknown = parser.parse_known_args()

    # Before anything else, and without a venv or an import: asking a broken
    # install what it is must always work.
    if args.show_version:
        print(read_version_file())
        return

    # Before the venv and before a single wheel, for the same reason as
    # `--versao`: this one runs on every launcher start when the auto-check is
    # on, and `pacct.update` deliberately needs nothing but the standard
    # library to answer. Paying the bootstrap here would put seconds between
    # the double click and the menu.
    if args.verificar:
        raise SystemExit(run_check())

    # A bundle installs from its own wheels, and does NOT need to be asked.
    # `vendor/` exists in a bundle and never in a clone, so its presence is the
    # question already answered: an engineer who unzips the package and runs
    # `app.py --web` in a substation has no index to reach, and requiring them
    # to remember a flag for that is requiring them to know why it broke.
    # `--online` is the escape hatch for a vendor/ that is wrong for this
    # machine.
    offline = not args.online and (args.offline or args.instalar
                                   or VENDOR_DIR.is_dir())

    use_break_system = args.no_venv
    if not args.no_venv and not is_inside_target_venv():
        if create_venv():
            relaunch_in_venv()
        else:
            use_break_system = True

    if args.reverter:
        run_rollback()
        return

    if args.update_deps:
        install_requirements(allow_break=use_break_system, upgrade=True)
        return
    if not args.skip_install:
        install_requirements(allow_break=use_break_system, offline=offline)

    if args.instalar:
        run_install()
        return
    if args.instalar_em:
        run_install_into(args.instalar_em)
        return
    if args.atualizar:
        run_update(assume_yes=args.assume_yes)
        return

    extra = list(unknown)
    if args.config:
        extra.extend(["--config", args.config])

    if args.web:
        run_web(extra, args.port)
    else:
        run_cli(extra)


if __name__ == "__main__":
    main()
