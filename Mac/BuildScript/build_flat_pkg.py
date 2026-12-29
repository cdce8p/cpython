import argparse
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET


def run_pkgbuild(
    root: Path,
    pkg_id: str,
    version: str,
    install_location: str,
    out_pkg: Path,
    min_os_version: str,
    scripts_dir: Path | None = None,
) -> None:
    """Build a flat component .pkg with BundleIsRelocatable disabled."""
    with tempfile.TemporaryDirectory() as tmp:
        plist_path = Path(tmp) / "component.plist"
        subprocess.run(
            ["pkgbuild", "--analyze", "--root", str(root), str(plist_path)],
            check=True,
        )
        with plist_path.open("rb") as f:
            comp_plist = plistlib.load(f)
        for item in comp_plist:
            item["BundleIsRelocatable"] = False
        with plist_path.open("wb") as f:
            plistlib.dump(comp_plist, f)

        cmd = [
            "pkgbuild",
            "--root", str(root),
            "--min-os-version", min_os_version,
            "--compression", "latest",
            "--component-plist", str(plist_path),
            "--identifier", pkg_id,
            "--version", version,
            "--install-location", install_location,
        ]
        if scripts_dir is not None:
            cmd += ["--scripts", str(scripts_dir)]
        cmd.append(str(out_pkg))
        subprocess.run(cmd, check=True)


def strip_pyc(root: Path) -> None:
    """Remove precompiled .pyc files (postinstall scripts regenerate them)."""
    for pyc in root.rglob("*.pyc"):
        pyc.unlink()


def build_freethreaded_pkg(
    ft_root: Path,
    ver: str,
    full_ver: str,
    flat_dir: Path,
    min_os_version: str,
) -> tuple[Path, str, str, str] | None:
    """Build optional PythonFreeThreaded-<ver>.pkg from a --enable-freethreading _root."""
    ft_fw = ft_root / "Library/Frameworks/PythonT.framework"
    if not ft_fw.exists():
        return None

    pkg_id = f"org.python.Python.PythonFreeThreaded-{ver}"
    pkg_name = f"PythonFreeThreaded-{ver}.pkg"
    flat_pkg = flat_dir / pkg_name

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "root"
        shutil.copytree(ft_fw, root / "Library/Frameworks/PythonT.framework", symlinks=True)

        ver_dir = root / f"Library/Frameworks/PythonT.framework/Versions/{ver}"
        doc_dir = ver_dir / "share/doc"
        if doc_dir.exists():
            shutil.rmtree(doc_dir)
        strip_pyc(ver_dir)

        ft_bin = ft_root / "usr/local/bin"
        if ft_bin.is_dir():
            dest_bin = root / "usr/local/bin"
            dest_bin.mkdir(parents=True, exist_ok=True)
            for item in ft_bin.iterdir():
                if f"{ver}t" in item.name or item.name in ("python3t", "python3t-config"):
                    shutil.copy2(item, dest_bin / item.name, follow_symlinks=False)

        template_path = Path(__file__).resolve().parent / "scripts/postflight.framework"
        script_text = (
            template_path.read_text(encoding="utf-8")
            .replace("@PYVER@", ver)
            .replace("Python.framework", "PythonT.framework")
            .replace("python${PYVER}", "python${PYVER}t")
        )
        scripts_dir = Path(tmp) / "scripts"
        scripts_dir.mkdir()
        postinstall = scripts_dir / "postinstall"
        postinstall.write_text(script_text, encoding="utf-8")
        postinstall.chmod(0o755)

        run_pkgbuild(
            root=root,
            pkg_id=pkg_id,
            version=full_ver,
            install_location="/",
            out_pkg=flat_pkg,
            min_os_version=min_os_version,
            scripts_dir=scripts_dir,
        )

    title = "Free-threaded Python"
    desc = (
        "This optional package installs a free-threaded Python framework, "
        "including a separate Python interpreter capable of running without "
        "the global interpreter lock. It is installed independently of the "
        "normal interpreter and includes its own standard library and "
        "site-packages. See the installer ReadMe and the release notice for "
        "more information."
    )
    return flat_pkg, pkg_id, title, desc


def load_pkg_description(pkg: Path) -> tuple[str, str]:
    """Read human-readable title and description from Description.plist."""
    candidates = [
        pkg / "Contents/Resources/English.lproj/Description.plist",
        pkg / "Contents/Resources/en.lproj/Description.plist",
        pkg / "Contents/Resources/Description.plist",
    ]
    for path in candidates:
        if path.exists():
            with path.open("rb") as f:
                desc = plistlib.load(f)
            return (
                desc.get("IFPkgDescriptionTitle", pkg.stem),
                desc.get("IFPkgDescriptionDescription", ""),
            )
    return pkg.stem, ""


def main() -> None:
    parser = argparse.ArgumentParser(description="Build flat macOS Python installer .pkg")
    parser.add_argument("--mpkg", type=Path, default=Path("Python.mpkg"))
    parser.add_argument("--ft-root", type=Path, default=None)
    parser.add_argument("--flat-dir", type=Path, default=Path("flat-pkgs"))
    parser.add_argument("--out-dir", type=Path, default=Path("out"))
    parser.add_argument("--min-os-version", default="10.15")
    args = parser.parse_args()

    mpkg: Path = args.mpkg
    flat_dir: Path = args.flat_dir
    out_dir: Path = args.out_dir
    min_os_version: str = args.min_os_version

    shutil.rmtree(flat_dir, ignore_errors=True)
    flat_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    with (mpkg / "Contents/Info.plist").open("rb") as f:
        mpkg_info = plistlib.load(f)

    full_ver = mpkg_info["CFBundleShortVersionString"]
    major = mpkg_info["IFMajorVersion"]
    minor = mpkg_info["IFMinorVersion"]
    ver = f"{major}.{minor}"

    dist = ET.Element("installer-gui-script", minSpecVersion="2")
    ET.SubElement(dist, "title").text = mpkg_info.get("CFBundleGetInfoString", "Python")
    ET.SubElement(dist, "welcome", file="Welcome.rtf")
    ET.SubElement(dist, "readme", file="ReadMe.rtf")
    ET.SubElement(dist, "license", file="License.rtf")
    # "allow" shows the Standard Install page with a "Customize" button
    ET.SubElement(dist, "options", customize="allow", requireScripts="false")
    outline = ET.SubElement(dist, "choices-outline")

    # Preserve the exact package ordering defined in Python.mpkg's Info.plist
    pkg_entries = mpkg_info.get("IFPkgFlagPackageList", [])
    if pkg_entries:
        pkg_paths = [
            mpkg / "Contents/Packages" / entry["IFPkgFlagPackageLocation"]
            for entry in pkg_entries
        ]
    else:
        pkg_paths = sorted((mpkg / "Contents/Packages").glob("*.pkg"))

    script_names = ("preflight", "postflight", "preinstall", "postinstall")
    # pkg_id -> (title, description, required, start_selected)
    pkg_meta: dict[str, tuple[str, str, bool, bool]] = {}
    flat_pkgs: list[Path] = []

    for pkg in pkg_paths:
        if not pkg.exists():
            continue

        name = pkg.name
        with (pkg / "Contents/Info.plist").open("rb") as f:
            info = plistlib.load(f)

        title, description = load_pkg_description(pkg)
        pkg_id = info["CFBundleIdentifier"]
        pkg_ver = info["CFBundleShortVersionString"]
        required = bool(info.get("IFPkgFlagIsRequired", False))
        pkg_meta[pkg_id] = (title, description, required, True)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            install_loc = info["IFPkgFlagDefaultLocation"]
            root = tmp_path / "root"
            # Only nest /Applications/Python 3.x under /Applications so pkgbuild
            # preserves its folder icon xattr without treating Python.framework
            # as a full-bundle replacement under /.
            if install_loc.startswith("/Applications/"):
                rel = Path(install_loc).relative_to("/Applications")
                install_loc = "/Applications"
                target = root / rel
            else:
                target = root
            target.mkdir(parents=True)
            subprocess.run(
                ["pax", "-rzf", str((pkg / "Contents/Archive.pax.gz").resolve())],
                cwd=str(target),
                check=True,
            )

            if "PythonFramework" in pkg_id:
                strip_pyc(target)

            scripts_dir: Path | None = None
            res_dir = pkg / "Contents/Resources"
            if res_dir.is_dir() and any((res_dir / s).exists() for s in script_names):
                scripts_dir = tmp_path / "scripts"
                scripts_dir.mkdir()
                for s in script_names:
                    src = res_dir / s
                    if src.exists():
                        dst_name = {"postflight": "postinstall", "preflight": "preinstall"}.get(s, s)
                        dst = scripts_dir / dst_name
                        shutil.copy2(src, dst)
                        dst.chmod(0o755)

            flat_pkg = flat_dir / name
            run_pkgbuild(
                root=root,
                pkg_id=pkg_id,
                version=pkg_ver,
                install_location=install_loc,
                out_pkg=flat_pkg,
                min_os_version=min_os_version,
                scripts_dir=scripts_dir,
            )
            flat_pkgs.append(flat_pkg)

    if args.ft_root is not None:
        ft_result = build_freethreaded_pkg(args.ft_root, ver, full_ver, flat_dir, min_os_version)
        if ft_result is not None:
            ft_pkg, ft_id, ft_title, ft_desc = ft_result
            flat_pkgs.append(ft_pkg)
            pkg_meta[ft_id] = (ft_title, ft_desc, False, True)

    dist_xml = out_dir / "Distribution.xml"
    synth_cmd = ["productbuild", "--synthesize"]
    for fp in flat_pkgs:
        synth_cmd += ["--package", str(fp)]
    synth_cmd.append(str(dist_xml))
    subprocess.run(synth_cmd, check=True)

    tree = ET.parse(dist_xml)
    dist = tree.getroot()

    # Add title, welcome, readme, license, and allow Customize
    title_el = dist.find("title")
    if title_el is None:
        title_el = ET.Element("title")
        dist.insert(0, title_el)
    title_el.text = mpkg_info.get("CFBundleGetInfoString", "Python")

    for tag, filename in (
        ("conclusion", "Conclusion.rtf"),
        ("license", "License.rtf"),
        ("readme", "ReadMe.rtf"),
        ("welcome", "Welcome.rtf"),
    ):
        if dist.find(tag) is None:
            dist.insert(1, ET.Element(tag, file=filename))

    options_el = dist.find("options")
    if options_el is None:
        options_el = ET.SubElement(dist, "options")
    options_el.set("customize", "allow")

    # Unwrap <line choice="default"> synthesized by productbuild so individual choices show directly
    outline = dist.find("choices-outline")
    if outline is not None:
        default_line = outline.find("line[@choice='default']")
        if default_line is not None:
            children = list(default_line)
            outline.remove(default_line)
            outline.extend(children)

    default_choice = dist.find("choice[@id='default']")
    if default_choice is not None:
        dist.remove(default_choice)

    # Apply human-readable titles, descriptions, and required flags to synthesized choices
    for choice in dist.findall("choice"):
        pkg_ref = choice.find("pkg-ref")
        if pkg_ref is not None and pkg_ref.get("id") in pkg_meta:
            title, description, required, start_selected = pkg_meta[pkg_ref.get("id")]
            choice.set("title", title)
            choice.set("description", description)
            choice.attrib.pop("selected", None)
            choice.set("start_selected", "true" if start_selected else "false")
            choice.set("enabled", "false" if required else "true")
            choice.set("visible", "true")

    tree.write(dist_xml, encoding="utf-8", xml_declaration=True)

    out_pkg = out_dir / f"python-{full_ver}-macos11.pkg"
    subprocess.run(
        [
            "productbuild",
            "--distribution", str(dist_xml),
            "--resources", str(mpkg / "Contents/Resources"),
            "--package-path", str(flat_dir),
            str(out_pkg),
        ],
        check=True,
    )
    print(f"Built {out_pkg}")


if __name__ == "__main__":
    main()
