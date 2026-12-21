"""Run every test without pytest: unittest classes and plain test_ functions. WSL: python scripts/run-tests.py [name ...]"""
import glob, importlib, inspect, os, sys, traceback, unittest
root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
os.chdir(root)
sys.path.insert(0, root)
ok, bad, suite = 0, [], unittest.TestSuite()
for f in sorted(glob.glob("tests/test_*.py")):
    name = os.path.basename(f)[:-3]
    if sys.argv[1:] and name not in sys.argv[1:]:
        continue
    m = importlib.import_module("tests." + name)
    suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(m))
    for n, fn in inspect.getmembers(m, inspect.isfunction):
        if n.startswith("test_") and fn.__module__ == m.__name__:
            try:
                fn()
                ok += 1
            except Exception:
                bad.append(n)
                traceback.print_exc()
r = unittest.TextTestRunner(verbosity=0).run(suite)
fails = len(r.failures) + len(r.errors)
print(f"functions: {ok} ok, {len(bad)} failed {bad}; unittest: {r.testsRun} run, {fails} failed")
sys.exit(bool(bad or fails))
