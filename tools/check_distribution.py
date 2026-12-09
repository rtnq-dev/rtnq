"""VS06 distribution validation from an exact tracked checkout; no upload.

Run with build, setuptools and wheel installed in an isolated environment.
Build a direct wheel and sdist, rebuild a wheel from the inspected sdist,
check their contents and metadata, and smoke-test both installed wheels.
"""
import base64
import csv
from email.parser import BytesParser
from hashlib import sha256
import io
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def run(*args, cwd=ROOT, capture=False):
    return subprocess.run([str(arg) for arg in args], cwd=cwd, check=True,
                          timeout=240, text=True, capture_output=capture)


def metadata(data, expected_version):
    info = BytesParser().parsebytes(data)
    assert info["Name"] == "rtnq", info["Name"]
    assert info["Version"] == expected_version, info["Version"]
    assert info["Requires-Python"] == ">=3.12", info["Requires-Python"]
    assert not info.get_all("Requires-Dist"), info.get_all("Requires-Dist")
    assert info["License-Expression"] == "Apache-2.0", info["License-Expression"]
    assert "LICENSE" in info.get_all("License-File", [])


def safe_name(name):
    path = PurePosixPath(name)
    assert not path.is_absolute() and ".." not in path.parts and "\\" not in name, name
    return path


def inspect_wheel(wheel, source_files, version):
    assert wheel.name == f"rtnq-{version}-py3-none-any.whl", wheel.name
    info_dir = f"rtnq-{version}.dist-info"
    expected_info = {f"{info_dir}/{name}" for name in (
        "METADATA", "WHEEL", "entry_points.txt", "top_level.txt", "RECORD", "licenses/LICENSE")}
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        for name in names:
            safe_name(name)
        assert len(names) == len(set(names)), "Duplicate wheel member"
        assert set(names) == set(source_files) | expected_info, sorted(set(names) ^ (set(source_files) | expected_info))
        metadata(archive.read(f"{info_dir}/METADATA"), version)
        wheel_info = BytesParser().parsebytes(archive.read(f"{info_dir}/WHEEL"))
        assert wheel_info["Root-Is-Purelib"].lower() == "true"
        assert wheel_info.get_all("Tag") == ["py3-none-any"]
        assert "rtnq = rtnq.cli:main" in archive.read(f"{info_dir}/entry_points.txt").decode()
        record = f"{info_dir}/RECORD"
        rows = list(csv.reader(io.StringIO(archive.read(record).decode("utf-8"))))
        assert len(rows) == len(names) and {row[0] for row in rows} == set(names)
        for name, digest, size in rows:
            if name == record:
                assert digest == size == ""
            else:
                data = archive.read(name)
                encoded = base64.urlsafe_b64encode(sha256(data).digest()).decode().rstrip("=")
                assert digest == "sha256=" + encoded and int(size) == len(data), name
        for name, expected in source_files.items():
            assert archive.read(name) == expected, name
        assert archive.read(f"{info_dir}/licenses/LICENSE") == (ROOT / "LICENSE").read_bytes()


def inspect_sdist(sdist, source_files, version, source):
    expected_root = f"rtnq-{version}"
    assert sdist.name == expected_root + ".tar.gz"
    allowed = {"LICENSE", "README.md", "pyproject.toml", "MANIFEST.in",
               "PKG-INFO", "setup.cfg"}
    allowed |= {"src/" + name for name in source_files}
    allowed |= {"src/rtnq.egg-info/" + name for name in (
        "PKG-INFO", "SOURCES.txt", "dependency_links.txt", "entry_points.txt", "top_level.txt")}
    with tarfile.open(sdist, "r:gz") as archive:
        found = set()
        for member in archive.getmembers():
            name = safe_name(member.name)
            assert name.parts and name.parts[0] == expected_root, member.name
            if member.isdir():
                continue
            assert member.isfile(), member.name
            relative = str(PurePosixPath(*name.parts[1:]))
            assert relative in allowed and relative not in found, relative
            found.add(relative)
            data = archive.extractfile(member).read()
            if relative.startswith("src/rtnq/"):
                assert data == source_files[relative[4:]], relative
            elif relative in ("LICENSE", "README.md", "pyproject.toml", "MANIFEST.in"):
                assert data == (source / relative).read_bytes(), relative
            elif relative in ("PKG-INFO", "src/rtnq.egg-info/PKG-INFO"):
                metadata(data, version)
        assert found == allowed, sorted(allowed - found)


def main():
    import argparse
    import shutil
    from ast import literal_eval

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path,
                        help="Preserve fully validated distributions")
    args = parser.parse_args()
    output = args.output_dir.resolve() if args.output_dir else None
    if output is not None and output.exists():
        raise SystemExit("Output directory already exists")

    version = literal_eval((ROOT / "src/rtnq/_version.py").read_text().split("__version__ = ", 1)[1].strip())
    commit = run("git", "rev-parse", "HEAD", capture=True).stdout.strip()
    print("Framework commit:", commit, flush=True)
    with TemporaryDirectory(prefix="rtnq-dist-") as folder:
        work = Path(folder)
        snapshot = work / "source.zip"
        run("git", "archive", "--format=zip", "-o", snapshot, commit)
        source = work / "source"
        with zipfile.ZipFile(snapshot) as archive:
            for name in archive.namelist():
                safe_name(name)
            archive.extractall(source)
        # All tracked runtime source, including internal experimental modules.
        source_files = {str(path.relative_to(source / "src").as_posix()): path.read_bytes()
                        for path in (source / "src/rtnq").rglob("*") if path.is_file()}
        assert source_files and all(name.endswith(".py") or name == "rtnq/studio.html"
                                    for name in source_files)
        direct = work / "direct"
        rebuilt = work / "rebuilt"
        run(sys.executable, "-m", "build", "--wheel", "--sdist", "--no-isolation",
            "--outdir", direct, source)
        wheel, = direct.glob("*.whl")
        sdist, = direct.glob("*.tar.gz")
        inspect_sdist(sdist, source_files, version, source)
        inspect_wheel(wheel, source_files, version)
        run(sys.executable, "-m", "pip", "wheel", "--no-index", "--no-deps",
            "--no-build-isolation", "--wheel-dir", rebuilt, sdist, cwd=work)
        other, = rebuilt.glob("*.whl")
        inspect_wheel(other, source_files, version)
        for artifact in (wheel, sdist, other):
            print(f"SHA256 {sha256(artifact.read_bytes()).hexdigest()} {artifact.stat().st_size} bytes {artifact.relative_to(work)}", flush=True)
        for artifact in (wheel, other):
            run(sys.executable, ROOT / "tools/smoke_package.py", "--wheel", artifact)
        if output is not None:
            output.mkdir(parents=True, exist_ok=False)
            for artifact in (wheel, sdist):
                destination = output / artifact.name
                shutil.copyfile(artifact, destination)
                assert destination.read_bytes() == artifact.read_bytes()
                print(f"VALIDATED ARTIFACT: {destination}", flush=True)
        print("DISTRIBUTION VALIDATION: PASS (no publication)", flush=True)


if __name__ == "__main__":
    main()
