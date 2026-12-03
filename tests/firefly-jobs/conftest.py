import importlib.util, pathlib, sys

SCRIPTS = pathlib.Path(__file__).resolve().parents[2] / "apps" / "firefly-importer" / "scripts"
# In a pod, Python puts the script's own directory on the path, where firefly_common.py sits
# beside it; the tests need the same to import a job that uses it.
sys.path.insert(0, str(SCRIPTS))

def _load(name):
    """Import a job script by path.

    The scripts ship inside a ConfigMap, so they are not an installable package.
    They must import with no environment set, which is why every job reads its
    configuration inside main() rather than at module level.
    """
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod
