#!/usr/bin/env python3
"""Check the built api and SDK wheels the way the host and an upgrading app install them.

``check_api_surface.py`` reads the source; this installs the *built* wheels into
clean venvs, because an editable or path install exposes the whole
``application_sdk/`` tree and would pass every check without testing anything.

1. **Disjoint wheels.** Every file under ``application_sdk/`` ships in exactly
   one wheel: the listed files in the api wheel only, the rest in the SDK wheel,
   and every tracked source file in one of the two. (Two wheels owning one file
   means uninstalling either deletes it while the other still reports installed.)
2. **Upgrade from a release.** Starting from ``--from-release`` of
   ``atlan-application-sdk`` (which owned these files alone):

   * ``uv pip install -U`` the new wheels — how the fleet and the host install —
     and assert every listed file is on disk and the worker imports;
   * pip's uninstall of the old release deletes the files the api wheel has just
     written, so assert the documented recovery works:
     ``pip install --force-reinstall atlan-application-sdk-api``.
3. **Api alone.** Install only the api wheel (core dependencies), import every
   core module, and fail if any unlisted ``application_sdk`` module loads or the
   process exceeds ``--max-rss-mb``. Again with only the ``obstore`` extra,
   importing the core and object-store modules (the host's store calls the
   worker's ``storage.ops``, which must not need python-dotenv, which the
   ``sql`` and ``aws`` extras bring). Again with every extra installed,
   importing every listed module. Then serve a ``DefaultHandler`` with ``build_asgi_app``:
   ``/health`` is 200, a non-object body on ``/workflows/v1/auth`` is a 422,
   auth / check / metadata answer, and an ``AuthError`` carrying a DSN answers
   with the password redacted from the body.
   The object store, in every api venv: with ``[obstore]``, the config and
   file routes round-trip through a ``HostObjectStore`` over obstore's
   ``MemoryStore``, with a missing config answering 404, and
   ``HostObjectStore.from_env()`` builds the S3, GCS and Azure store from the
   chart aliases. In the core install, without obstore, a configured bucket
   gives no store and the config route answers 503, so it never crashes.
4. **Each module alone.** Step 3 imports the modules in one process, in sorted
   order, so a module that only imports because an earlier one already loaded
   its dependency would pass. In every api venv, ``python -I`` imports each
   listed module in a fresh process and names every one that fails.

The wheels are built the way ``tag-and-publish.yaml`` publishes them: plain
``uv build`` (an sdist, then the wheel built from that sdist). The probe picks
the ``.whl`` for each distribution and requires its sdist beside it, so a build
that skipped the sdist (``--wheel``, which builds from the tree) is reported.

Usage::

    uv build -o dist . && uv build -o dist packages/api
    python3 .github/scripts/probe_api_wheels.py --dist dist --from-release 3.39.1

``--from-release latest-tag`` starts from the newest ``vX.Y.Z`` tag reachable
from HEAD that is older than the built wheels (CI's choice: the release this
commit would upgrade from).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_api_surface  # noqa: E402
import gen_api_files  # noqa: E402
import import_smoke  # noqa: E402

_ALONE = r"""
import importlib, resource, sys
to_import = sys.argv[1].split(",")
listed = sys.argv[3].split(",")
for m in to_import:
    importlib.import_module(m)
extra = sorted(
    m for m in sys.modules
    if (m == "application_sdk" or m.startswith("application_sdk."))
    and m not in listed
    and getattr(sys.modules[m], "__file__", None)  # a namespace dir has no file
)
if extra:
    sys.exit(f"api-only install loaded unlisted modules: {extra[:10]}")
rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
rss_mb = rss / 1024 / (1024 if sys.platform == "darwin" else 1)
if rss_mb > float(sys.argv[2]):
    sys.exit(f"api-only import RSS {rss_mb:.0f} MB exceeds {sys.argv[2]} MB")
from fastapi.testclient import TestClient
from application_sdk.handler import DefaultHandler
from application_sdk.handler.asgi import build_asgi_app
client = TestClient(build_asgi_app(DefaultHandler(), app_name="probe"), raise_server_exceptions=False)
assert client.get("/health").status_code == 200, "GET /health"
bad = client.post("/workflows/v1/auth", content=b"[1]", headers={"content-type": "application/json"})
# A 422 on both surfaces, never echoing the body (one of the split's two
# deliberate fixes; it used to be a bare 500).
assert bad.status_code == 422, f"non-object body answered {bad.status_code}"
creds = {"credentials": [{"key": "username", "value": "u"}], "connection_config": {"host": "h"}}
for route in ("auth", "check", "metadata"):
    r = client.post(f"/workflows/v1/{route}", json=creds)
    assert r.status_code == 200 and isinstance(r.json(), dict), f"{route}: {r.status_code} {r.text[:200]}"
empty = client.post("/workflows/v1/auth", json={"credentials": []})
assert isinstance(empty.json(), dict), f"empty credentials answered a bare {empty.status_code}"

from application_sdk.errors import AuthError
class _Failing(DefaultHandler):
    async def test_auth(self, input):
        raise AuthError(message="bad password for postgres://u:secret@h/db")
failing = TestClient(build_asgi_app(_Failing(), app_name="probe"), raise_server_exceptions=False)
r = failing.post("/workflows/v1/auth", json=creds)
assert r.status_code != 500 or isinstance(r.json(), dict), "AppError answered a bare 500"
assert "secret" not in r.text, "AppError response leaked the DSN password"
extra = sorted(
    m for m in sys.modules
    if (m == "application_sdk" or m.startswith("application_sdk."))
    and m not in listed
    and getattr(sys.modules[m], "__file__", None)  # a namespace dir has no file
)
if extra:
    sys.exit(f"serving requests loaded unlisted modules: {extra[:10]}")
print(f"{sys.argv[4]}: {len(to_import)} modules, {rss_mb:.0f} MB, auth/check/metadata + AppError path OK")
"""

_STORE = r"""
import base64, hashlib, os, sys
leg, listed = sys.argv[1], sys.argv[2].split(",")
from fastapi.testclient import TestClient
from application_sdk.handler import DefaultHandler
from application_sdk.handler.asgi import build_asgi_app, default_object_store
from application_sdk.handler.object_routes import HostObjectStore

def _env(**values):
    for name in [n for n in os.environ if n.startswith(("ATLAN_S3_", "ATLAN_GCP_", "ATLAN_AZURE_"))]:
        del os.environ[name]
    os.environ.update(values)

# The sidecar check below expects the default; the caller's env may say otherwise.
os.environ["ATLAN_STORAGE_WRITE_SIDECARS"] = "true"
if sys.argv[3] == "core":
    # No obstore: a configured bucket must degrade to 503, never crash.
    _env(ATLAN_S3_BUCKET="probe-bucket", ATLAN_S3_REGION="us-east-1")
    assert default_object_store() is None, "core install built a store without obstore"
    client = TestClient(build_asgi_app(DefaultHandler(), app_name="probe"), raise_server_exceptions=False)
    r = client.get("/workflows/v1/config/guid-1?type=credentials")
    assert r.status_code == 503, f"core install, configured bucket: config answered {r.status_code}"
    summary = "no obstore -> 503"
else:
    from obstore.store import MemoryStore
    store = HostObjectStore(MemoryStore(), kind="memory")
    client = TestClient(build_asgi_app(DefaultHandler(), app_name="probe", object_store=store), raise_server_exceptions=False)
    body = {"host": "db.example", "port": 5432}
    r = client.post("/workflows/v1/config/guid-1?type=credentials", json=body)
    assert r.status_code == 200, f"config write: {r.status_code} {r.text[:200]}"
    r = client.get("/workflows/v1/config/guid-1?type=credentials")
    assert r.status_code == 200 and r.json()["data"] == body, f"config read: {r.status_code} {r.text[:200]}"
    r = client.get("/workflows/v1/config/missing?type=credentials")
    assert r.status_code == 404, f"missing config answered {r.status_code}"
    r = client.post("/workflows/v1/file", files={"file": ("rows.csv", b"a,b\n1,2\n", "text/csv")})
    assert r.status_code == 200 and r.json()["data"]["fileSize"] == 8, f"upload: {r.status_code} {r.text[:200]}"
    # The worker's integrity sidecar, written by the host's upload too.
    import obstore
    uploaded = r.json()["data"]["key"]
    sidecar = bytes(obstore.get(store._store, uploaded + ".sha256").bytes())
    assert sidecar == hashlib.sha256(b"a,b\n1,2\n").hexdigest().encode(), f"upload sidecar: {sidecar!r}"
    # Dummy, non-secret values: building a store makes no request.
    key = base64.b64encode(b"probe-key-not-real-0000000000000").decode()
    for kind, values in (
        ("s3", {"ATLAN_S3_BUCKET": "probe-bucket", "ATLAN_S3_REGION": "us-east-1"}),
        ("gcs", {"ATLAN_GCP_BUCKET": "probe-bucket", "ATLAN_GCP_HMAC_ACCESS_KEY": "probe-id", "ATLAN_GCP_HMAC_SECRET": "probe-secret"}),
        ("azure", {"ATLAN_AZURE_STORAGE_ACCOUNT": "probeaccount", "ATLAN_AZURE_STORAGE_CONTAINER": "objectstore", "ATLAN_AZURE_STORAGE_ACCESS_KEY": key}),
    ):
        _env(**values)
        built = HostObjectStore.from_env()
        assert repr(built) == f"HostObjectStore({kind})", f"from_env for {kind} built {built!r}"
    summary = "config/file round trip + sidecar + 404 + S3/GCS/Azure from_env"
extra = sorted(
    m for m in sys.modules
    if (m == "application_sdk" or m.startswith("application_sdk."))
    and m not in listed
    and getattr(sys.modules[m], "__file__", None)
)
if extra:
    sys.exit(f"object-store routes loaded unlisted modules: {extra[:10]}")
print(f"{leg}: object store OK ({summary})")
"""

_PRESENT = r"""
import sys, sysconfig
from pathlib import Path
site = Path(sysconfig.get_paths()["purelib"])
missing = [f for f in sys.argv[1].split(",") if not (site / f).is_file()]
if missing:
    sys.exit(f"upgrade left listed files missing: {missing}")
import application_sdk.execution, application_sdk.handler.service  # the worker still imports
print("upgrade: every listed file present, worker imports")
"""


def _version_tuple(text: str) -> tuple[int, ...] | None:
    parts = text.split(".")
    return tuple(int(p) for p in parts) if all(p.isdigit() for p in parts) else None


def resolve_release(value: str, root: Path, below: str | None = None) -> str:
    """``value`` itself, or for ``latest-tag`` the newest reachable release tag.

    With ``below`` (the version being probed), the newest release strictly older
    than it. On main right after a release the built wheels carry the released
    version, and pip treats an equal version as already installed — the probe
    would upgrade nothing and test a mix no real upgrade produces.
    """
    if value != "latest-tag":
        return value
    tags = subprocess.run(
        ["git", "tag", "--list", "v[0-9]*", "--merged", "HEAD", "--sort=-v:refname"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    ceiling = _version_tuple(below) if below else None
    for tag in tags:
        version = tag.removeprefix("v")
        parsed = _version_tuple(version)
        if parsed is not None and (ceiling is None or parsed < ceiling):
            return version
    raise ValueError(f"no release tag below {below} reachable from HEAD")


def _wheel(dist: Path, prefix: str) -> Path:
    """The one wheel of distribution ``prefix`` in ``dist`` (sdists ignored)."""
    (wheel,) = [
        w for w in dist.glob(f"{prefix}-*.whl") if w.name.split("-")[0] == prefix
    ]
    return wheel


def sdist_problems(dist: Path, wheels: list[Path]) -> list[str]:
    """Each wheel must have the sdist it was built from beside it.

    ``tag-and-publish.yaml`` publishes from plain ``uv build``: an sdist, then a
    wheel built *from that sdist*. ``uv build --wheel`` builds from the source
    tree instead, so a file the sdist drops would ship in CI's wheel and be
    missing from the published one. A matching ``<name>-<version>.tar.gz`` is
    the evidence the wheel came the publish way.
    """
    problems = []
    for wheel in wheels:
        name, version = wheel.name.split("-")[:2]
        if not (dist / f"{name}-{version}.tar.gz").is_file():
            problems.append(
                f"{wheel.name}: no {name}-{version}.tar.gz beside it — build with "
                "plain `uv build` (sdist, then wheel from it), as the release does"
            )
    return problems


def import_each_alone(python: Path, modules: list[str], jobs: int = 8) -> list[str]:
    """Import every module in its own fresh ``python -I`` process.

    ``import_smoke.check_imports`` does the work (the conformance release gate
    uses it the same way); ``-I`` keeps the cwd and ``PYTHON*`` variables off
    ``sys.path``, so only the installed wheels are importable. Returns one line
    per module that did not import, naming it with the last line of its error.
    """
    return [
        f"{f.target}: {(f.output.splitlines() or ['(no output)'])[-1]}"
        for f in import_smoke.check_imports(str(python), modules, jobs)
    ]


def _digests(wheel: Path) -> dict[str, str]:
    with zipfile.ZipFile(wheel) as zf:
        return {
            n: hashlib.sha256(zf.read(n)).hexdigest()
            for n in zf.namelist()
            if n.startswith("application_sdk/")
        }


def partition(api: Path, sdk: Path, listed: list[str], tracked: set[str]) -> list[str]:
    """Each ``application_sdk/`` file in exactly one wheel, and the right one."""
    a, s = set(_digests(api)), set(_digests(sdk))
    problems = [f"{n}: ships in both wheels" for n in sorted(a & s)]
    problems += [
        f"{n}: listed but not in the api wheel" for n in sorted(set(listed) - a)
    ]
    problems += [
        f"{n}: in the api wheel but not listed" for n in sorted(a - set(listed))
    ]
    problems += [f"{n}: in neither wheel" for n in sorted(tracked - a - s)]
    return problems


def tracked_files(root: Path) -> set[str]:
    """Source files under ``application_sdk/`` that git tracks."""
    out = subprocess.run(
        ["git", "ls-files", "application_sdk"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return {line for line in out.splitlines() if line}


#: Seconds any one venv creation or install may take. Each reaches a package
#: index; a stalled one fails the probe instead of holding the job until the
#: workflow's own timeout kills it.
INSTALL_TIMEOUT_S = 600


def _install(argv: list[str]) -> None:
    subprocess.run(argv, check=True, timeout=INSTALL_TIMEOUT_S)


def _venv(where: Path) -> Path:
    _install(["uv", "venv", "-q", str(where)])
    return where / "bin" / "python"


def _pip(python: Path, *args: str) -> None:
    """``uv pip install`` into *python*'s venv."""
    _install(["uv", "pip", "install", "-q", "--python", str(python), *args])


def _pip_module(python: Path, *args: str) -> None:
    """``pip install`` run by *python* itself (the pip upgrade path)."""
    _install([str(python), "-m", "pip", "install", "-q", *args])


class ApiLeg(NamedTuple):
    """One api-only venv the probe installs and checks."""

    name: str
    #: What ``uv pip install`` gets: the api wheel, with or without extras.
    requirement: str
    #: Comma-separated modules imported (together, then each alone).
    modules: str
    #: Max RSS in MB for importing them.
    budget_mb: float
    #: ``core`` (no obstore: a configured bucket answers 503) or ``full``.
    store_mode: str


def api_legs(
    api: Path,
    listed: list[str],
    groups: dict[str, set[str]],
    extras: list[str],
    max_rss_mb: float,
) -> list[ApiLeg]:
    """The api-only installs to probe, and what each must import.

    *groups* maps a listed file to the seed groups that reach it (a file no
    group names is core's). *extras* are the non-core seed groups.
    """

    def modules(keep: Callable[[set[str]], bool]) -> str:
        return ",".join(
            check_api_surface.module_of(f)
            for f in listed
            if keep(groups.get(f, {"core"}))
        )

    uri = api.resolve().as_uri()
    every = ",".join(extras)
    return [
        # The core install is what every hosted app pays: held to the budget.
        ApiLeg(
            "api core", str(api), modules(lambda g: "core" in g), max_rss_mb, "core"
        ),
        # Only the obstore extra: the host's store calls the worker's
        # storage.ops, whose closure must import without what the other extras
        # bring (python-dotenv, which constants needs).
        ApiLeg(
            "api [obstore]",
            f"atlan-application-sdk-api[obstore] @ {uri}",
            modules(lambda g: bool(g & {"core", "obstore"})),
            10_000,
            "full",
        ),
        # Only the cloudstore extra: a customer's bucket opens without what the
        # worker alone installs (azure-identity, google-auth).
        ApiLeg(
            "api [cloudstore]",
            f"atlan-application-sdk-api[cloudstore] @ {uri}",
            modules(lambda g: bool(g & {"core", "cloudstore"})),
            10_000,
            "full",
        ),
        # Every extra installed: every listed module must import and serve.
        ApiLeg(
            f"api [{every}]",
            f"atlan-application-sdk-api[{every}] @ {uri}",
            modules(lambda _g: True),
            10_000,
            "full",
        ),
    ]


def run_leg(leg: ApiLeg, tmp: Path, every: str) -> list[str]:
    """Install *leg* into a fresh venv under *tmp* and return its failures.

    *every* is all listed modules: anything else under ``application_sdk``
    that loads is unlisted. Runs from *tmp*, outside the repo.
    """
    failures: list[str] = []
    py = _venv(tmp / leg.name.replace(" ", "-").strip("[]"))
    _pip(py, leg.requirement, "httpx")
    done = subprocess.run(
        [str(py), "-c", _ALONE, leg.modules, str(leg.budget_mb), every, leg.name],
        cwd=tmp,
    )
    if done.returncode:
        failures.append(f"{leg.name} install failed")
    done = subprocess.run(
        [str(py), "-c", _STORE, leg.name, every, leg.store_mode], cwd=tmp
    )
    if done.returncode:
        failures.append(f"{leg.name}: object-store routes failed")
    names = leg.modules.split(",")
    alone = import_each_alone(py, names, jobs=min(16, os.cpu_count() or 4))
    failures += [f"{leg.name}: does not import alone: {a}" for a in alone]
    print(f"{leg.name}: {len(names) - len(alone)}/{len(names)} modules import alone")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--from-release", required=True)
    parser.add_argument("--max-rss-mb", type=float, default=120)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)

    api = _wheel(args.dist, "atlan_application_sdk_api")
    sdk = _wheel(args.dist, "atlan_application_sdk")
    listed = check_api_surface.listed_files(args.root)
    failures = sdist_problems(args.dist, [api, sdk])
    failures += partition(api, sdk, listed, tracked_files(args.root))

    with tempfile.TemporaryDirectory() as tmp:
        built = sdk.name.split("-")[1]
        release = resolve_release(args.from_release, args.root, below=built)

        # uv: how the fleet image and the host install. Must just work.
        py = _venv(Path(tmp) / "upgrade-uv")
        _pip(py, f"atlan-application-sdk=={release}")
        _pip(py, "-U", str(api), str(sdk))
        done = subprocess.run([str(py), "-c", _PRESENT, ",".join(listed)], cwd=tmp)
        if done.returncode:
            failures.append(
                f"uv upgrade from {release} left a broken install (listed files "
                "missing, or the worker does not import)"
            )

        # pip: its uninstall of the old release deletes the files the api wheel
        # just wrote. The release note gives the recovery; assert it works.
        py = _venv(Path(tmp) / "upgrade-pip")
        _pip(py, f"atlan-application-sdk=={release}")
        _pip(py, "pip")
        _pip_module(py, "-U", str(api), str(sdk))
        _pip_module(py, "--force-reinstall", "--no-deps", str(api))
        done = subprocess.run([str(py), "-c", _PRESENT, ",".join(listed)], cwd=tmp)
        if done.returncode:
            failures.append(
                f"pip upgrade from {release} plus `pip install --force-reinstall "
                "atlan-application-sdk-api` did not restore a working install"
            )

        groups = gen_api_files.file_groups(args.root)
        extras = sorted(g for g in gen_api_files.seed_groups(args.root) if g != "core")
        every = ",".join(check_api_surface.module_of(f) for f in listed)
        # cwd outside the repo: ``python -c`` puts the cwd on sys.path, and the
        # source tree there would hide what the wheel is missing.
        for leg in api_legs(api, listed, groups, extras, args.max_rss_mb):
            failures += run_leg(leg, Path(tmp), every)

    for failure in failures:
        print(f"::error::{failure}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
