"""Verify that the event commit contains fresh Tailwind CSS."""

import base64
import concurrent.futures
import contextlib
import hashlib
import http.server
import io
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tarfile
import threading
import time
from urllib.parse import quote, unquote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


REGISTRY = "registry.npmjs.org"
NODE_ARCHIVE = "node-v26.15.0-linux-x64.tar.xz"
PNPM_ARCHIVE = "pnpm-linux-x64.tar.gz"
TOOLCHAINS = (
    (NODE_ARCHIVE, "https://nodejs.org/download/release/v26.15.0/" + NODE_ARCHIVE,
     "8cca2e7a67e8e7d21ba7929638b18c5ad1c77a3229c1105b687dd1522b7c3fc6",
     "node-v26.15.0-linux-x64/bin/node",
     "8d6c23efd53826dd23137d83c44b504c0909357067947bfc3245513ad42027c6"),
    (PNPM_ARCHIVE, "https://github.com/pnpm/pnpm/releases/download/v12.29.0/" + PNPM_ARCHIVE,
     "a53b536f534d100d1b1d7e7409495910bd52b2014a73156ae1dd463db8b61eaf", "pnpm",
     "30fef989473de6601a64e1fb2ec6769f0eb272f568187eb1cc3452d59008a381"),
)
LOCK_HASH = "63341c6d3000cc7655cb056b8d8e43df532bf1dd4a40bce115082904994b2ba7"
CSS = Path("assets/css/tailwind.css")
TAILWIND = "tailwindcss@3.4.17"
SKIPPED = "fsevents@2.3.3"
BUILD_COMMAND = (
    "tailwindcss -c ./tailwind.config.cjs -i ./styles/tailwind.input.css "
    "-o ./assets/css/tailwind.css --minify"
)
INPUTS = (
    "package.json", "pnpm-lock.yaml", "tailwind.config.cjs", "styles/tailwind.input.css",
    "index.html", "index-en.html", "hakkimda.html", "hakkimda-en.html",
)
NAME = r"(?:@[a-z0-9._-]+/)?[a-z0-9._-]+"
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
IDENTITY = re.compile(f"{NAME}@{VERSION}")


class VerificationError(Exception):
    """A verification gate rejected some run evidence."""


def require(condition, message):
    if not condition:
        raise VerificationError(message)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_digest(path, expected, size=None):
    actual = file_digest(path)
    require(actual == expected and (size is None or path.stat().st_size == size),
            f"{path.name}: expected SHA-256 {expected}; got {actual}, {path.stat().st_size} bytes")
    print(f"{path.name}: sha256={actual} bytes={path.stat().st_size}", flush=True)


def process(args, *, cwd=None, env=None, limit=30):
    """Capture diagnostics and terminate the owned process group on exit or interruption."""
    started = time.monotonic()
    with subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=True) as child:
        try:
            stdout, stderr = child.communicate(timeout=limit)
        except subprocess.TimeoutExpired as error:
            tail = (error.output or b"") + (error.stderr or b"")
            raise VerificationError(
                f"{args[0]} {args[1]} exceeded {limit}s: {tail[-5000:].decode(errors='replace')}"
            ) from error
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
    print(f"{Path(args[0]).name} {args[1]}: exit={child.returncode} "
          f"seconds={time.monotonic() - started:.2f}", flush=True)
    return child.returncode, stdout, stderr


def checked(args, **options):
    code, stdout, stderr = process(args, **options)
    require(code == 0, f"{args[0]} {args[1]} failed ({code}): "
            f"{(stdout + stderr)[-5000:].decode(errors='replace')}")
    return stdout


# This parser is only for the byte-pinned, single-document lockfile above.
# It supports its indentation, plain/single-quoted scalars, and shallow flow
# collections. Unsupported YAML features and duplicate keys are errors.
def scalar(token):
    if token.startswith("'"):
        require(re.fullmatch(r"'[^']*'", token), f"Invalid quoted lockfile value: {token}")
        return token[1:-1]
    if token in ("true", "false"):
        return token == "true"
    require(re.fullmatch(r"[A-Za-z0-9.@/_:+~^><=|() \-]+", token),
            f"Unsupported lockfile value: {token}")
    return token


def pair(line):
    match = re.fullmatch(r"('[^']+'|[A-Za-z0-9.@/_()+\-]+):(?: (.+))?", line)
    require(match, f"Unsupported lockfile mapping: {line}")
    return scalar(match[1]), match[2]


def flow(value):
    if value.startswith("{") and value.endswith("}"):
        fields = [pair(piece) for piece in value[1:-1].split(", ")] if value != "{}" else []
        require(len(dict(fields)) == len(fields) and all(v is not None for _, v in fields),
                f"Invalid lockfile flow mapping: {value}")
        return {k: scalar(v) for k, v in fields}
    if value.startswith("[") and value.endswith("]"):
        return [scalar(part) for part in value[1:-1].split(", ")] if value != "[]" else []
    return scalar(value)


def lock_document(raw):
    lines = []
    for line in raw.decode("utf-8").splitlines():
        value = line.lstrip(" ")
        if value:
            depth = len(line) - len(value)
            require(depth % 2 == 0 and depth <= 12 and value.rstrip() == value,
                    f"Invalid lockfile indentation: {line}")
            lines.append((depth, value))

    def block(index, depth):
        sequence = lines[index][1].startswith("- ")
        result = [] if sequence else {}
        while index < len(lines) and lines[index][0] == depth:
            line = lines[index][1]
            index += 1
            if sequence:
                require(line.startswith("- "), f"Mixed lockfile collection: {line}")
                result.append(scalar(line[2:]))
                continue
            key, value = pair(line)
            require(key not in result, f"Duplicate lockfile key: {key}")
            if value is None:
                require(index < len(lines) and lines[index][0] == depth + 2,
                        f"Missing lockfile value for {key}")
                result[key], index = block(index, depth + 2)
            else:
                result[key] = flow(value)
        return result, index

    require(lines and lines[0][0] == 0, "Missing lockfile mapping")
    result, index = block(0, 0)
    require(index == len(lines) and isinstance(result, dict), "Unsupported lockfile layout")
    return result


def registry_url(name, version=None):
    require(re.fullmatch(NAME, name), f"Unexpected registry name: {name}")
    if version is None:
        return f"https://{REGISTRY}/{quote(name, safe='@')}"
    require(re.fullmatch(VERSION, version), f"Unexpected registry version: {version}")
    return f"https://{REGISTRY}/{name}/-/{name.rsplit('/', 1)[-1]}-{version}.tgz"


def graph_from_lock(path):
    check_digest(path, LOCK_HASH, 23397)
    doc = lock_document(path.read_bytes())
    require(set(doc) == {"lockfileVersion", "settings", "importers", "packages", "snapshots"}
            and doc["lockfileVersion"] == "9.0", "Unexpected lockfile schema")
    require(doc["settings"] == {"autoInstallPeers": True, "excludeLinksFromLockfile": False},
            "Unexpected lockfile settings")
    require(doc["importers"] == {".": {"devDependencies": {
        "tailwindcss": {"specifier": "3.4.17", "version": "3.4.17"}}}},
        "Unexpected root dependencies")
    packages = doc["packages"]
    snapshots = doc["snapshots"]
    ids = {ref.split("(", 1)[0]: ref for ref in snapshots}
    require(len(ids) == len(snapshots) == len(packages) == 72 and set(ids) == set(packages),
            "Unexpected snapshot identities or peer variants")
    edges = {}
    kinds = {"regular": 0, "peer": 0, "skipped": 0}
    for identity, package in packages.items():
        require(IDENTITY.fullmatch(identity), f"Invalid package identity: {identity}")
        name, version = identity.rsplit("@", 1)
        resolution = package["resolution"]
        require(set(resolution) == {"integrity", "tarball"}
                and resolution["tarball"] == registry_url(name, version)
                and re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", resolution["integrity"]),
                f"Unsupported registry identity for {identity}")
        require(set(package) <= {"resolution", "engines", "hasBin", "os", "cpu", "libc",
                                 "peerDependencies", "peerDependenciesMeta"},
                f"Unsupported package fields for {identity}: {package.keys()}")
        require(not package.get("cpu") and not package.get("libc")
                and package.get("os", []) == (["darwin"] if identity == SKIPPED else []),
                f"Unexpected platform constraints for {identity}")
        ref = ids[identity]
        snap = snapshots[ref]
        require(set(snap) <= {"dependencies", "optionalDependencies", "optional",
                              "transitivePeerDependencies"}, f"Unknown snapshot fields for {ref}")
        peer_declarations = package.get("peerDependencies", {})
        bindings = {}
        raw_context = ref[len(identity):]
        for part in re.findall(r"\(([^()]+)\)", raw_context):
            require(IDENTITY.fullmatch(part), f"Unsupported peer context for {ref}")
            peer = part.rsplit("@", 1)[0]
            require(peer in peer_declarations and peer not in bindings,
                    f"Unexpected peer binding for {ref}: {part}")
            bindings[peer] = part
        require(raw_context == "".join(f"({v})" for v in bindings.values()),
                f"Ambiguous peer context for {ref}")
        unresolved = set(peer_declarations) - set(bindings)
        require(unresolved == ({"ts-node"} if identity.startswith("postcss-load-config@") else set())
                and all(package.get("peerDependenciesMeta", {}).get(n) == {"optional": True}
                        for n in unresolved), f"Unexpected unresolved peers for {ref}")
        require(snap.get("transitivePeerDependencies", []) in ([], ["ts-node"])
                and snap.get("optional", False) == (identity == SKIPPED), f"Unexpected optional state for {ref}")
        actual_edges = {}
        bound = set()
        for kind in ("dependencies", "optionalDependencies"):
            for dep, value in snap.get(kind, {}).items():
                target_ref = f"{dep}@{value}"
                target = target_ref.split("(", 1)[0]
                require(ids.get(target) == target_ref and dep not in actual_edges,
                        f"Unexpected dependency target {ref} -> {target_ref}")
                if target == SKIPPED:
                    require(identity.startswith("chokidar@") and kind == "optionalDependencies",
                            f"Unexpected skipped edge in {ref}")
                    kinds["skipped"] += 1
                    continue
                if dep in bindings:
                    require(bindings[dep] == target, f"Incorrect peer target {ref} -> {target}")
                    bound.add(dep)
                    kinds["peer"] += 1
                else:
                    require(kind == "dependencies" and dep not in peer_declarations,
                            f"Unexpected non-peer optional edge in {ref}")
                    kinds["regular"] += 1
                actual_edges[dep] = target
        require(bound == set(bindings), f"Peer bindings missing links in {ref}")
        if identity != SKIPPED:
            edges[identity] = actual_edges
    require(kinds == {"regular": 87, "peer": 5, "skipped": 1} and len(edges) == 71,
            f"Incorrect expected graph: {kinds}")
    visited = set()
    pending = [TAILWIND]
    while pending:
        next_id = pending.pop()
        if next_id not in visited:
            visited.add(next_id)
            pending.extend(edges[next_id].values())
    require(visited == set(edges), "Unreachable entries in Linux dependency graph")
    return packages, edges


def archive_name(value):
    while value.startswith("./"):
        value = value[2:]
    require(value and not value.startswith("/") and "\\" not in value and ":" not in value
            and all(ord(c) >= 32 and ord(c) != 127 for c in value)
            and all(part not in ("", ".", "..") for part in value.rstrip("/").split("/")),
            f"Unsafe archive path: {value!r}")
    return value.rstrip("/")


def archive_members(archive, *, links, size_limit):
    members = {}
    total = 0
    for member in archive:
        if member.isdir() and member.name in (".", "./"):
            continue
        name = archive_name(member.name)
        accepted = member.type in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE)
        require(accepted or (links and (member.issym() or member.islnk())),
                f"Unsupported archive entry: {name} ({member.type!r})")
        require(name not in members and not member.mode & 0o7000 and not member.sparse
                and member.size >= 0, f"Conflicting or unsafe archive entry: {name}")
        total += member.size
        members[name] = member
        require(len(members) <= 10000 and total <= size_limit, "Archive expansion limit exceeded")
    require(members, "Archive has no entries")
    for name, member in members.items():
        for ancestor in list(PurePosixPath(name).parents)[:-1]:
            parent = members.get(ancestor.as_posix())
            require(parent is None or parent.isdir(), f"Archive entry has non-directory parent: {name}")
        if member.issym() or member.islnk():
            target = member.linkname
            require(target and not target.startswith("/") and "\\" not in target and ":" not in target,
                    f"Unsafe link: {name} -> {target}")
            relative = posixpath.join(posixpath.dirname(name), target) if member.issym() else target
            resolved = archive_name(posixpath.normpath(relative))
            require(resolved in members and members[resolved].isfile(),
                    f"Link does not resolve to an internal regular file: {name} -> {target}")
            yield name, member, resolved
        else:
            yield name, member, None


def extract_toolchain(source, destination):
    with tarfile.open(source, "r:*") as archive:
        entries = list(archive_members(archive, links=True, size_limit=512 * 1024**2))
        destination.mkdir()
        for name, member, _ in entries:
            path = destination / name
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as reader, path.open("xb") as output:
                    shutil.copyfileobj(reader, output)
                require(path.stat().st_size == member.size, f"Truncated archive entry {name}")
                path.chmod(member.mode & 0o755)
        for name, member, target in entries:
            if target is None:
                continue
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if member.islnk():
                os.link(destination / target, path)
            else:
                path.symlink_to(member.linkname)


def package_contents(data, resolution, identity):
    sri = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")
    require(sri == resolution["integrity"], f"SHA-512 package integrity mismatch for {identity}")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        entries = list(archive_members(archive, links=False, size_limit=24 * 1024**2))
        files = {}
        manifest = None
        for path, member, _ in entries:
            require(path == "package" or path.startswith("package/"), f"Unexpected package path {path}")
            if member.isfile():
                require(path.startswith("package/"), f"Unexpected regular member {path}")
                name = path.removeprefix("package/")
                with archive.extractfile(member) as reader:
                    raw = reader.read()
                require(len(raw) == member.size, f"Truncated member {path}")
                files[name] = sha256(raw)
                if name == "package.json":
                    manifest = json.loads(raw)
        require(manifest and f"{manifest['name']}@{manifest['version']}" == identity,
                f"Archive manifest identity mismatch for {identity}")
        return files, manifest


def checked_url(url, hosts):
    split = urlsplit(url)
    require(split.scheme == "https" and split.netloc in hosts and not split.fragment,
            f"Unexpected HTTPS destination: {split.scheme}://{split.netloc}")
    return split


class RestrictedRedirect(HTTPRedirectHandler):
    def __init__(self, original, hosts):
        self.original = original
        self.hosts = hosts

    def redirect_request(self, request, fp, code, msg, headers, new_url):
        require(self.original != REGISTRY, "Registry redirects are outside the approved request set")
        checked_url(new_url, self.hosts)
        return super().redirect_request(request, fp, code, msg, headers, new_url)


def fetch(url, hosts, limit, accept):
    origin = checked_url(url, hosts).netloc
    client = build_opener(ProxyHandler({}), RestrictedRedirect(origin, hosts))
    request = Request(url, headers={"Accept": accept, "Accept-Encoding": "identity",
                                    "User-Agent": "portfolio-linux-css-verification"})
    with client.open(request, timeout=25) as response:
        checked_url(response.url, hosts)
        require(response.status == 200 and response.headers.get("Content-Encoding", "identity") == "identity",
                "Unexpected HTTPS response")
        raw = response.read(limit + 1)
        require(0 < len(raw) <= limit, "Unexpected HTTPS response size")
        return raw


def metadata_matches(raw, name, resolutions):
    obj = json.loads(raw)
    require(obj["name"] == name, f"Registry metadata identity mismatch for {name}")
    for version, resolution in resolutions.items():
        dist = obj["versions"][version]["dist"]
        require({k: dist[k] for k in ("integrity", "tarball")} == resolution,
                f"Registry content does not match the lock for {name}@{version}")


def registry_plan(packages, linux):
    groups = {}
    archives = {}
    for identity, pkg in packages.items():
        name, version = identity.rsplit("@", 1)
        resolution = pkg["resolution"]
        groups.setdefault(name, {})[version] = resolution
        if identity in linux:
            archives[identity] = resolution
    return groups, archives


def cache_name(key):
    return sha256(key.encode("utf-8"))


def fetch_registry(cache, groups, archives):
    cache.mkdir()

    def metadata(item):
        name, resolutions = item
        raw = fetch(registry_url(name), {REGISTRY}, 42_000_000, "application/json")
        metadata_matches(raw, name, resolutions)
        (cache / cache_name("metadata/" + name)).write_bytes(raw)

    def package(item):
        identity, resolution = item
        raw = fetch(resolution["tarball"], {REGISTRY}, 12_000_000, "application/octet-stream")
        package_contents(raw, resolution, identity)
        (cache / cache_name("archive/" + identity)).write_bytes(raw)

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(metadata, groups.items()))
        list(pool.map(package, archives.items()))
    print(f"Official registry: verified {len(groups)} metadata records and "
          f"{len(archives)} SHA-512 package archives", flush=True)


def copy_inputs(repo, work, event_commit):
    actual = checked(["git", "rev-parse", "HEAD"], cwd=repo).decode().strip()
    require(actual == event_commit and re.fullmatch(r"[0-9a-f]{40}", actual),
            "Checkout differs from the event commit")
    project = work / "project"
    project.mkdir()
    css_path = CSS.as_posix()
    entry = checked(["git", "ls-tree", "-z", actual, "--", css_path], cwd=repo)
    require(re.fullmatch(rb"100(?:644|755) blob [0-9a-f]{40}\t" + re.escape(css_path.encode()) + rb"\0", entry),
            "The event commit must contain a regular stylesheet")
    reference = checked(["git", "show", f"{actual}:{css_path}"], cwd=repo)
    require(reference, "The committed stylesheet is empty")
    (work / "reference.css").write_bytes(reference)
    for name in INPUTS:
        contents = checked(["git", "show", f"{actual}:{name}"], cwd=repo)
        dest = project / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(contents)
    check_digest(project / "package.json",
                 "24489a75d76d8caa8ad54fc112aae1d57e3ce48a0031503b66b5b41fdd533743", 380)
    current = json.loads((project / "package.json").read_bytes())
    require(current["scripts"] == {"build:css": BUILD_COMMAND}
            and current["engines"] == {"node": "26.15.0", "pnpm": "12.29.0"}
            and current["packageManager"] == "pnpm@12.29.0"
            and current["devDependencies"] == {"tailwindcss": "3.4.17"}
            and not ({"dependencies", "optionalDependencies", "pnpm"} & current.keys()),
            "Unexpected migrated manifest")
    require(not any((project / name).exists() for name in ("package-lock.json", "node_modules", CSS)),
            "The isolated build workspace already contains stale build state")
    return project


def toolchain_paths(work):
    return tuple(work / ("toolchain-" + str(i)) / binary
                 for i, (_, _, _, binary, _) in enumerate(TOOLCHAINS))


def check_libraries():
    require(Path("/lib64/ld-linux-x86-64.so.2").is_file(), "Missing glibc x86-64 loader")
    getconf = checked(["/usr/bin/getconf", "GNU_LIBC_VERSION"]).decode().strip()
    match = re.fullmatch(r"glibc (\d+)\.(\d+)", getconf)
    require(match and tuple(map(int, match.groups())) >= (2, 28), f"Unsupported libc: {getconf}")
    listing = checked(["/usr/sbin/ldconfig", "-p"]).decode()
    needed = {"libatomic.so.1", "libstdc++.so.6", "libgcc_s.so.1", "libdl.so.2", "libm.so.6",
              "libpthread.so.0", "libc.so.6", "librt.so.1"}
    found = {line.split()[0] for line in listing.splitlines() if re.search(r"\(libc6,x86-64(?:,|\))", line)}
    require(needed <= found, f"Missing x86-64 runtime libraries: {sorted(needed - found)}")
    print(f"Loader and shared-library availability verified ({getconf})", flush=True)


def prepare(repo, work, event_commit):
    project = copy_inputs(repo, work, event_commit)
    packages, linux = graph_from_lock(project / "pnpm-lock.yaml")
    for i, (name, url, expected, binary, binary_hash) in enumerate(TOOLCHAINS):
        hosts = {"nodejs.org"} if i == 0 else {"github.com", "release-assets.githubusercontent.com"}
        archive = work / name
        archive.write_bytes(fetch(url, hosts, 55_000_000, "application/octet-stream"))
        check_digest(archive, expected)
        destination = work / ("toolchain-" + str(i))
        extract_toolchain(archive, destination)
        check_digest(destination / binary, binary_hash)
    check_libraries()
    fetch_registry(work / "registry", *registry_plan(packages, linux))
    (work / "input-hashes.json").write_text(
        json.dumps({"inputs": {name: file_digest(project / name) for name in INPUTS},
                    "reference_css": file_digest(work / "reference.css")}), encoding="utf-8")


def private_network(parent_network):
    require(os.readlink("/proc/self/ns/net") != parent_network,
            "The verifier is still in the runner network namespace")
    require({name for _, name in socket.if_nameindex()} == {"lo"},
            "Unexpected network interface in verifier namespace")
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    require(os.geteuid() != 0 and os.getgroups() == [] and status["NoNewPrivs"].strip() == "1"
            and int(status["CapEff"].strip(), 16) == 0 and int(status["CapBnd"].strip(), 16) == 0,
            "Verifier did not drop root, supplementary groups and capabilities")
    print("Verifier is unprivileged in a separate loopback-only network namespace", flush=True)


def private_environment(work, node):
    home = work / "home"
    cfg = work / "config"
    tmp = work / "tmp"
    cache = work / "cache"
    state = work / "state"
    store = work / "store"
    data = work / "data"
    bins = work / "bin"
    for path in (home, cfg, tmp, cache, state, store, data, bins):
        path.mkdir()
    shutil.copyfile(node, bins / "node")
    (bins / "node").chmod(0o500)
    check_digest(bins / "node", TOOLCHAINS[0][4])
    for command in ("sh", "dirname", "sed", "uname", "basename"):
        (bins / command).symlink_to(Path("/usr/bin") / command)
    empty = cfg / "empty.npmrc"
    empty.touch()
    env = {
        "PATH": str(bins), "HOME": str(home), "TMPDIR": str(tmp), "CI": "true", "LANG": "C.UTF-8",
        "XDG_CONFIG_HOME": str(cfg), "XDG_CACHE_HOME": str(cache), "XDG_DATA_HOME": str(data),
        "XDG_STATE_HOME": str(state), "PNPM_HOME": str(home / "pnpm"),
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(empty),
        "PNPM_CONFIG_PM_ON_FAIL": "ignore", "PNPM_CONFIG_RUNTIME": "false",
        "PNPM_CONFIG_RUNTIME_ON_FAIL": "error", "PNPM_CONFIG_VERIFY_DEPS_BEFORE_RUN": "error",
        "PNPM_CONFIG_IGNORE_SCRIPTS": "true", "PNPM_CONFIG_IGNORE_PNPMFILE": "true",
        "PNPM_CONFIG_ENABLE_PRE_POST_SCRIPTS": "false", "PNPM_CONFIG_UPDATE_NOTIFIER": "false",
        "PNPM_CONFIG_STRICT_SSL": "true", "PNPM_CONFIG_VERIFY_STORE_INTEGRITY": "true",
        "PNPM_CONFIG_STRICT_STORE_PKG_CONTENT_CHECK": "true",
        "PNPM_CONFIG_REGISTRY": f"https://{REGISTRY}/", "PNPM_CONFIG_NODE_LINKER": "isolated",
        "PNPM_CONFIG_ENABLE_GLOBAL_VIRTUAL_STORE": "false", "PNPM_CONFIG_FETCH_RETRIES": "0",
        "PNPM_CONFIG_CONFIG_DIR": str(cfg), "PNPM_CONFIG_USERCONFIG": str(empty),
        "PNPM_CONFIG_GLOBALCONFIG": str(empty), "PNPM_CONFIG_CACHE_DIR": str(cache),
        "PNPM_CONFIG_STORE_DIR": str(store), "PNPM_CONFIG_STATE_DIR": str(state),
        "PNPM_CONFIG_TRUST_LOCKFILE": "false",
    }
    return env, empty


def certificate(work):
    root = work / "relay-ca.pem"
    root_key = work / "relay-ca.key"
    leaf = work / "relay.pem"
    leaf_key = work / "relay.key"
    csr = work / "relay.csr"
    extensions = work / "relay.cnf"
    extensions.write_text(
        f"[server]\nsubjectAltName=DNS:{REGISTRY}\nbasicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n", encoding="ascii")
    openssl = "/usr/bin/openssl"
    checked([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-subj", "/CN=Portfolio CSS isolated relay CA", "-addext", "basicConstraints=critical,CA:TRUE",
             "-addext", "keyUsage=critical,keyCertSign", "-keyout", str(root_key), "-out", str(root)])
    try:
        checked([openssl, "req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={REGISTRY}",
                 "-keyout", str(leaf_key), "-out", str(csr)])
        checked([openssl, "x509", "-req", "-days", "1", "-set_serial", "1", "-in", str(csr),
                 "-CA", str(root), "-CAkey", str(root_key), "-extfile", str(extensions),
                 "-extensions", "server", "-out", str(leaf)])
    finally:
        root_key.unlink()
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(leaf, leaf_key)
    leaf_key.unlink()
    tls.set_alpn_protocols(["http/1.1"])
    tls.set_servername_callback(lambda _, name, __: (
        None if name == REGISTRY else ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME
    ))
    auth = work / "relay.npmrc"
    auth.write_text(f"strict-ssl=true\ncafile={root.as_posix()}\n", encoding="utf-8")
    return auth, tls


def relay_request(host, method, path, headers, responses):
    parsed = urlsplit(path)
    require(host in (REGISTRY, REGISTRY + ":443") and method in ("GET", "HEAD")
            and not any((parsed.scheme, parsed.netloc, parsed.query, parsed.fragment))
            and parsed.path.startswith("/")
            and not any(headers.get(n) for n in ("Authorization", "Proxy-Authorization", "Cookie",
                                                 "Range", "Transfer-Encoding", "Content-Length")),
            "Disallowed registry request")
    route = unquote(parsed.path)
    require(route in responses, "Registry path is outside the approved set")
    return responses[route]


@contextlib.contextmanager
def registry_relay(tls, responses):
    """Serve only the local authenticated cache. This relay never contacts upstream."""
    events = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def setup(self):
            self.request.settimeout(15)
            super().setup()

        def send_error(self, code, message=None, explain=None):
            # BaseHTTPRequestHandler also routes unsupported methods and
            # malformed HTTP through here. Never log its raw error strings.
            events.append(("denied", f"HTTP {code}"))
            super().send_error(code)

        def reject(self):
            self.send_error(403)

        do_GET = do_HEAD = do_CONNECT = do_PUT = do_PATCH = do_DELETE = do_POST = reject

    class RegistryRequest(Handler):
        def do_GET(self):
            try:
                label, contents, media = relay_request(
                    self.headers.get("Host"), self.command, self.path, self.headers, responses)
            except (VerificationError, ValueError):
                self.reject()
                return
            self.send_response(200)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(contents)))
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command == "GET":
                self.wfile.write(contents)
            events.append((self.command, label))

        do_HEAD = do_GET

    class Tunnel(Handler):
        def do_CONNECT(self):
            if self.path != REGISTRY + ":443" or self.headers.get("Proxy-Authorization"):
                self.reject()
                return
            self.close_connection = True
            self.send_response_only(200, "Connection Established")
            self.end_headers()
            self.wfile.flush()
            try:
                with tls.wrap_socket(self.connection, server_side=True) as conn:
                    RegistryRequest(conn, self.client_address, self.server)
            except OSError:
                events.append(("denied", "TLS or relay transport error"))

    class Server(http.server.ThreadingHTTPServer):
        request_queue_size = 256
        daemon_threads = False

        def handle_error(self, request, client_address):
            events.append(("denied", "Relay request handler failed"))

    with Server(("127.0.0.1", 0), Tunnel) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", events
        finally:
            server.shutdown()
            thread.join()


def authenticated_responses(cache, groups, archives):
    result = {}
    manifests = {}
    for name, resolutions in groups.items():
        data = (cache / cache_name("metadata/" + name)).read_bytes()
        metadata_matches(data, name, resolutions)
        result["/" + name] = ("metadata " + name, data, "application/json")
    for identity, resolution in archives.items():
        data = (cache / cache_name("archive/" + identity)).read_bytes()
        manifests[identity] = package_contents(data, resolution, identity)
        path = urlsplit(resolution["tarball"]).path
        result[path] = ("archive " + identity, data, "application/octet-stream")
    return result, manifests


def install(project, pnpm, env, auth, tls, responses):
    events = []
    try:
        with registry_relay(tls, responses) as (proxy, events):
            guarded = env | {
                "HTTP_PROXY": proxy, "HTTPS_PROXY": proxy, "ALL_PROXY": proxy,
                "PNPM_CONFIG_HTTP_PROXY": proxy, "PNPM_CONFIG_HTTPS_PROXY": proxy,
                "PNPM_CONFIG_USERCONFIG": str(auth),
            }
            code, stdout, stderr = process(
                [str(pnpm), "install", "--frozen-lockfile", "--ignore-scripts", "--ignore-workspace",
                 "--npmrc-auth-file", str(auth), "--network-concurrency", "6", "--reporter", "ndjson"],
                cwd=project, env=guarded, limit=270)
    finally:
        # The relay has stopped accepting requests and joined its workers.
        print("Registry relay requests:", json.dumps(events), flush=True)
    require(code == 0, f"Frozen install failed ({code}): {(stdout + stderr)[-9000:].decode(errors='replace')}")
    denied = [detail for verb, detail in events if verb == "denied"]
    require(not denied, f"Registry relay denied {len(denied)} request(s): {denied}")
    require({detail for verb, detail in events if verb == "GET"}
            == {label for label, _, _ in responses.values()}, "Unexpected registry request set")
    rows = [json.loads(line) for line in (stdout + b"\n" + stderr).splitlines() if line.startswith(b"{")]
    checks = [r for r in rows if r.get("name") == "pnpm:lockfile-verification"]
    stages = [r["stage"] for r in rows if r.get("name") == "pnpm:stage"]
    lifecycle = [r for r in rows if r.get("name", "").startswith("pnpm:lifecycle")]
    require(not lifecycle, "Unexpected pnpm lifecycle execution")
    require(not [r for r in rows if r.get("level") == "error"]
            and stages == ["importing_started", "importing_done"]
            and checks and checks[-1].get("status") == "done" and checks[-1].get("checked") == 72,
            f"Frozen installation did not complete the expected import and verification: {stages}, {checks[-1:]}")
    print("Frozen install verified 72 lock entries; no resolution stage or lifecycle event", flush=True)


def module_entries(directory):
    entries = {}
    for path in directory.iterdir():
        if path.name.startswith("."):
            continue
        if path.name.startswith("@"):
            require(path.is_dir() and not path.is_symlink(), f"Invalid scope directory {path}")
            for child in path.iterdir():
                entries[f"{path.name}/{child.name}"] = child
        else:
            entries[path.name] = path
    require(all(re.fullmatch(NAME, name) for name in entries), f"Unexpected module names in {directory}")
    return entries


def check_links(actual, expected, locations):
    require(set(actual) == set(expected),
            f"Unexpected dependency links: expected {sorted(expected)}, found {sorted(actual)}")
    for name, identity in expected.items():
        path = actual[name]
        require(path.is_symlink() and path.resolve(strict=True) == locations[identity],
                f"Incorrect dependency link: {path} -> {identity}")


def declared_bins(manifest, package_path):
    bins = manifest.get("bin", {})
    if isinstance(bins, str):
        bins = {manifest["name"].rsplit("/", 1)[-1]: bins}
    result = {}
    for name, target in bins.items():
        require(re.fullmatch(r"[A-Za-z0-9._-]+", name), f"Unexpected binary name: {name}")
        relative = archive_name(target)
        path = (package_path / relative).resolve(strict=True)
        require(path.is_relative_to(package_path), f"Unexpected binary target for {name}")
        result.setdefault(name, set()).add((relative, path))
    return result


def possible_bins(identities, manifests, locations):
    result = {}
    for identity in identities:
        for name, targets in declared_bins(manifests[identity][1], locations[identity]).items():
            result.setdefault(name, set()).update(targets)
    return result


# The fixed sh.rs header + physical-directory prelude + platform block from
# pnpm v12.29.0 (cff245c), also present in the authenticated Linux archive.
SHIM_HEADER_SIZE = 3172
SHIM_HEADER_SHA256 = "244b27a90f07c66741ab85e2799fbd14b2eb7399b1d9af18cff4b45c884a3f12"
SHIM_EXEC_START = 'if [ -n "$exe" ] && [ -x "$basedir/node.exe" ]; then\n'


def check_shim_node_path(block, basedir, modules):
    if not block:
        return
    match = re.fullmatch(
        r'if \[ -z "\$NODE_PATH" \]; then\n  export NODE_PATH=([^\n]+)\nelse\n'
        r'  export NODE_PATH=\1:"\$NODE_PATH"\nfi\n', block)
    require(match, "Unsupported generated shim NODE_PATH block")
    words = match[1]
    require(not words.endswith(":"), "Empty generated shim NODE_PATH entry")
    while words:
        part = re.match(r"""'(?P<literal>[^'\n]+)'(?::|$)|"\$basedir_abs"/'(?P<relative>[^':\n]+)'(?::|$)""", words)
        require(part, "Unsupported generated shim NODE_PATH entry")
        if part["relative"] is not None:
            relative = Path(part["relative"])
            require(not relative.is_absolute(), "Absolute shim NODE_PATH in a relative entry")
            paths = [basedir / relative]
        else:
            paths = [Path(path) for path in part["literal"].split(":")]
        for path in paths:
            resolved = path.resolve()
            require(path.is_absolute() and resolved.name == "node_modules"
                    and resolved.is_relative_to(modules),
                    f"Generated shim NODE_PATH leaves the installed modules: {path}")
        words = words[part.end():]


def node_shim_dispatch(relative):
    posix = f'''"$basedir_abs"/'{relative}' '''
    windows = f'''"$basedir_win"/'{relative}' '''
    return SHIM_EXEC_START + (
        f'  exec "$basedir/node.exe"  {windows}"$@"\n'
        'elif [ -x "$basedir/node" ]; then\n'
        f'  exec "$basedir/node"  {posix}"$@"\n'
        'elif [ -n "$msys" ] && command -v node >/dev/null 2>&1; then\n'
        f'  exec node  {windows}"$@"\n'
        'elif command -v node >/dev/null 2>&1; then\n'
        f'  exec node  {posix}"$@"\n'
        'elif [ -n "$exe" ] && command -v node.exe >/dev/null 2>&1; then\n'
        f'  exec node.exe  {windows}"$@"\n'
        'else\n'
        f'  exec node  {posix}"$@"\nfi\n'
    )


def check_shim(path, allowed, modules):
    require(path.name in allowed and path.is_file() and path.stat().st_size <= 16_384,
            f"Unexpected generated executable shim: {path}")
    targets = {target for _, target in allowed[path.name]}
    if path.is_symlink():
        target = path.resolve(strict=True)
    else:
        raw = path.read_bytes()
        require(sha256(raw[:SHIM_HEADER_SIZE]) == SHIM_HEADER_SHA256,
                f"Unexpected generated shim header: {path}")
        content = raw[SHIM_HEADER_SIZE:].decode("utf-8")
        node_path, separator, tail = content.partition(SHIM_EXEC_START)
        require(separator, f"Missing generated shim dispatch: {path}")
        basedir = path.parent.resolve(strict=True)
        check_shim_node_path(node_path, basedir, modules)
        match = re.search(
            r'''\nelse\n  exec node  "\$basedir_abs"/'([A-Za-z0-9@_./()+ -]+)' "\$@"\nfi\n'''
            r'''# cmd-shim-target=([A-Za-z0-9@_./()+ -]+)\n\Z''', tail)
        require(match and not Path(match[1]).is_absolute()
                and separator + tail == node_shim_dispatch(match[1])
                    + f"# cmd-shim-target={match[2]}\n",
                f"Unsupported generated shim invocation: {path}")
        target = (basedir / match[1]).resolve()
        require((basedir / match[2]).resolve() == target, f"Conflicting shim target marker: {path}")
        require(all(not (basedir / name).exists() and not (basedir / name).is_symlink()
                    for name in ("node", "node.exe")), f"Unexpected shim-local Node executable: {path}")
    require(target in targets, f"Unexpected shim target: {path} -> {target}")
    with target.open("rb") as stream:
        require(stream.readline(64) == b"#!/usr/bin/env node\n",
                f"Unsupported installed shim target runtime: {target}")


def check_build_node(project, pnpm, env, work):
    # pnpm run prepends the project .bin and its bundled node-gyp-bin on this
    # standalone root with no runtime-provided PATH entries.
    controlled = work / "bin"
    require(env["PATH"] == str(controlled), "Unexpected build PATH")
    for directory in (project / "node_modules/.bin", pnpm.parent / "dist/node-gyp-bin"):
        for name in ("node", "node.exe"):
            candidate = directory / name
            require(not candidate.exists() and not candidate.is_symlink(),
                    f"Build PATH shadows the approved Node: {candidate}")
    require(shutil.which("node", path=str(controlled)) == str(controlled / "node"),
            "Build PATH does not resolve the controlled Node")
    check_digest(controlled / "node", TOOLCHAINS[0][4])


def installed_graph(project, expected, manifests):
    modules = (project / "node_modules").resolve(strict=True)
    virtual = modules / ".pnpm"
    locations = {}
    pending = {}
    for slot in virtual.iterdir():
        if slot.name == "node_modules" or slot.name.startswith(".") or not slot.is_dir():
            continue
        require(not slot.is_symlink(), f"Unexpected virtual-store junction: {slot}")
        collection = slot / "node_modules"
        contents = module_entries(collection)
        physical = [name for name, path in contents.items() if path.is_dir() and not path.is_symlink()]
        require(len(physical) == 1, f"Expected one physical package in {slot}")
        name = physical[0]
        package = contents.pop(name)
        manifest = json.loads((package / "package.json").read_bytes())
        identity = f"{manifest['name']}@{manifest['version']}"
        require(name == manifest["name"] and identity in expected and identity not in locations,
                f"Incorrect or duplicate installed identity: {identity}")
        locations[identity] = package.resolve(strict=True)
        pending[identity] = (contents, collection / ".bin")
    require(set(locations) == set(expected),
            f"Incorrect installed graph: missing={sorted(expected.keys() - locations.keys())}, "
            f"unexpected={sorted(locations.keys() - expected.keys())}")
    files_verified = 0
    shims = 0
    for identity, location in locations.items():
        links, bins = pending[identity]
        check_links(links, expected[identity], locations)
        files, _ = manifests[identity]
        commands = possible_bins((identity, *expected[identity].values()), manifests, locations)
        compared = set()
        for path in location.rglob("*"):
            relative = path.relative_to(location)
            if path.is_dir() and not path.is_symlink():
                continue
            canonical = relative.as_posix()
            if canonical in files:
                require(path.is_file() and not path.is_symlink() and file_digest(path) == files[canonical],
                        f"Installed package file differs from its archive: {identity}/{canonical}")
                compared.add(canonical)
            else:
                require(relative.parts[:-1] == ("node_modules", ".bin"),
                        f"Unexpected installed package file: {identity}/{canonical}")
                check_shim(path, commands, modules)
                shims += 1
        require(compared == files.keys(), f"Missing files in installed package {identity}")
        files_verified += len(compared)
        if bins.is_dir():
            for path in bins.iterdir():
                check_shim(path, commands, modules)
                shims += 1

    check_links(module_entries(modules), {"tailwindcss": TAILWIND}, locations)
    state = json.loads((modules / ".modules.yaml").read_bytes())
    require(state["packageManager"] == "pnpm@12.29.0" and state["skipped"] == [SKIPPED]
            and not state["pendingBuilds"] and not state["allowBuilds"],
            "Unexpected pnpm platform or lifecycle installation state")
    hoisted = virtual / "node_modules"
    for name, path in module_entries(hoisted).items() if hoisted.is_dir() else ():
        choices = {value for key, value in locations.items() if key.rsplit("@", 1)[0] == name}
        require(path.is_symlink() and path.resolve(strict=True) in choices,
                f"Unexpected private hoist: {path}")
    private_bins = hoisted / ".bin"
    if private_bins.is_dir():
        commands = possible_bins(locations, manifests, locations)
        for path in private_bins.iterdir():
            check_shim(path, commands, modules)
            shims += 1
    alias = modules / ".bin/tailwindcss"
    local = possible_bins((TAILWIND,), manifests, locations)
    for path in alias.parent.iterdir():
        check_shim(path, local, modules)
        shims += 1
    require(alias.is_file() and local.get("tailwindcss") == {
        ("lib/cli.js", locations[TAILWIND] / "lib/cli.js")
    }, "Verified local Tailwind CLI is missing")
    print(f"Installed graph: {len(locations)} identities, physical packages and virtual-store entries; "
          f"{sum(map(len, expected.values()))} dependency/peer links; "
          f"{files_verified} archive files matched; {shims} generated shims; "
          "fsevents and the optional ts-node peer absent; zero root production dependencies", flush=True)


def unchanged_inputs(project, inputs):
    for name, expected in inputs.items():
        require(file_digest(project / name) == expected, f"Build input changed: {name}")
    require(not (project / "package-lock.json").exists(), "npm lockfile appeared in the workspace")


def verify_css(reference, output, exit_code):
    require(reference.is_file() and not reference.is_symlink() and reference.stat().st_size > 0,
            "The retained committed stylesheet must be a nonempty regular file")
    if not output.is_file() or output.is_symlink() or output.stat().st_size == 0:
        raise VerificationError(f"CSS build exit={exit_code}; no fresh regular stylesheet with content was generated")
    expected = reference.read_bytes()
    actual = output.read_bytes()
    print(f"Expected CSS: {len(expected)} bytes, sha256={sha256(expected)}\n"
          f"Actual CSS:   {len(actual)} bytes, sha256={sha256(actual)}", flush=True)
    if expected != actual:
        common = next((i for i, (a, b) in enumerate(zip(expected, actual)) if a != b),
                      min(len(expected), len(actual)))
        raise VerificationError(
            f"CSS build exit={exit_code}; difference at byte {common} (zero-based); "
            f"expected={expected[common:common + 16].hex()} actual={actual[common:common + 16].hex()}"
        )
    require(exit_code == 0, f"CSS build failed (exit {exit_code}) despite matching output")
    print("Generated CSS matches the event-commit stylesheet byte-for-byte", flush=True)


def verify(work, host_network):
    private_network(host_network)
    node, pnpm = toolchain_paths(work)
    for executable, (_, _, _, _, wanted) in zip((node, pnpm), TOOLCHAINS):
        check_digest(executable, wanted)
    project = work / "project"
    fingerprints = json.loads((work / "input-hashes.json").read_bytes())
    inputs = fingerprints["inputs"]
    reference = work / "reference.css"
    reference_sha = fingerprints["reference_css"]
    check_digest(reference, reference_sha)
    require(set(inputs) == set(INPUTS) and inputs["pnpm-lock.yaml"] == LOCK_HASH,
            "Unexpected build input inventory")
    unchanged_inputs(project, inputs)
    require(not (project / "node_modules").exists() and not (project / CSS).exists(),
            "Fresh project workspace expected")
    packages, dependencies = graph_from_lock(project / "pnpm-lock.yaml")
    env, empty = private_environment(work, node)
    bare = work / "version-check"
    bare.mkdir()
    for executable, version in ((node, b"v26.15.0"), (pnpm, b"12.29.0")):
        reported = checked([str(executable), "--version"], cwd=bare, env=env).strip()
        require(reported == version, f"Unexpected {executable.name} version: {reported!r}")
        print(f"{executable.name} {reported.decode()}", flush=True)

    responses, manifests = authenticated_responses(work / "registry", *registry_plan(packages, dependencies))
    auth, tls = certificate(work)
    install(project, pnpm, env, auth, tls, responses)
    unchanged_inputs(project, inputs)
    installed_graph(project, dependencies, manifests)
    check_build_node(project, pnpm, env, work)

    output = project / CSS
    require(not output.exists() and not output.is_symlink(), "CSS was present before compilation")
    output.parent.mkdir(parents=True, exist_ok=False)
    code, stdout, stderr = process(
        [str(pnpm), "--ignore-workspace", "--npmrc-auth-file", str(empty), "run", "build:css"],
        cwd=project, env=env | {"PNPM_CONFIG_OFFLINE": "true"}, limit=90)
    print((stdout + stderr).decode(errors="replace"), flush=True)
    check_digest(reference, reference_sha)
    verify_css(reference, output, code)
    unchanged_inputs(project, inputs)


def interrupted(signum, _frame):
    raise VerificationError(f"Interrupted by signal {signum}")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupted)
    try:
        action, *args = sys.argv[1:]
        if action == "prepare" and len(args) == 3:
            prepare(Path(args[0]), Path(args[1]), args[2])
        elif action == "verify" and len(args) == 2:
            verify(Path(args[0]), args[1])
        else:
            raise VerificationError("Usage: verify_linux_css.py prepare REPO WORK SHA | verify WORK HOST_NET")
    except VerificationError as error:
        sys.exit(f"Linux CSS verification failed: {error}")
