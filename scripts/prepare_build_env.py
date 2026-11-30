"""Prepare an offline, isolated PyInstaller environment without changing Anaconda."""
import importlib.metadata
import pathlib
import shutil
import sys
import venv


def main():
    target = pathlib.Path(sys.argv[1]).resolve()
    venv.EnvBuilder(with_pip=False, system_site_packages=False).create(str(target))
    site = target / 'Lib' / 'site-packages'
    packages = ('PyInstaller', 'altgraph', 'packaging', 'pefile',
                'pyinstaller-hooks-contrib', 'pywin32-ctypes', 'setuptools')
    for name in packages:
        distribution = importlib.metadata.distribution(name)
        for entry in distribution.files or ():
            # Console wrappers are unnecessary, and must never escape this venv.
            if '..' in entry.parts or entry.is_absolute() or entry.suffix == '.pyc':
                continue
            source = pathlib.Path(distribution.locate_file(entry))
            destination = site / entry
            if source.is_file():
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(source), str(destination))
        print('Prepared:', name, distribution.version)


if __name__ == '__main__':
    main()
