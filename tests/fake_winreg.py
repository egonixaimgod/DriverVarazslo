"""Memóriában élő registry a színkezelés tesztjeihez: a `winreg` modul helyére tehető, a gépet nem éri el."""
import winreg as _real


class FakeWinreg:
    HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE = 'HKCU', 'HKLM'
    KEY_ALL_ACCESS, KEY_SET_VALUE = _real.KEY_ALL_ACCESS, _real.KEY_SET_VALUE
    REG_SZ, REG_DWORD, REG_MULTI_SZ = _real.REG_SZ, _real.REG_DWORD, _real.REG_MULTI_SZ

    class Key:
        def __init__(self, path):
            self.path = path

        def Close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def __init__(self, tree=None):
        self.keys = {}
        self.readonly = set()          # ezekbe az értékekbe (kulcs, érték) nem lehet írni
        for path, vals in (tree or {}).items():
            self._make(path)
            self.keys[path.lower()][1].update({n.lower(): (n, v) for n, v in vals.items()})

    def _make(self, path):
        parts = path.split('\\')
        for i in range(1, len(parts) + 1):
            p = '\\'.join(parts[:i])
            self.keys.setdefault(p.lower(), (p, {}))

    def _path(self, root, sub):
        base = root.path if isinstance(root, self.Key) else root
        return f'{base}\\{sub}' if sub else base

    def get(self, path, name):
        e = self.keys.get(path.lower())
        v = e and e[1].get(name.lower())
        return v[1] if v else None

    def _vals(self, key, name=None):
        if name is not None and (key.path.lower(), name.lower()) in self.readonly:
            raise PermissionError(5, 'Access is denied')
        return self.keys[key.path.lower()][1]

    def OpenKey(self, root, sub, _r=0, _a=0):
        p = self._path(root, sub)
        if p.lower() not in self.keys:
            raise FileNotFoundError(2, p)
        return self.Key(p)

    def CreateKeyEx(self, root, sub, _r=0, _a=0):
        p = self._path(root, sub)
        self._make(p)
        return self.Key(p)

    def QueryValueEx(self, key, name):
        v = self.keys[key.path.lower()][1].get(name.lower())
        if v is None:
            raise FileNotFoundError(2, name)
        val = v[1]
        return val, (self.REG_MULTI_SZ if isinstance(val, list) else self.REG_DWORD if isinstance(val, int) else self.REG_SZ)

    def SetValueEx(self, key, name, _r, _t, val):
        self._vals(key, name)[name.lower()] = (name, val)

    def DeleteValue(self, key, name):
        vals = self._vals(key, name)
        if name.lower() not in vals:
            raise FileNotFoundError(2, name)
        del vals[name.lower()]

    def EnumValue(self, key, i):
        vals = list(self.keys[key.path.lower()][1].values())
        if i >= len(vals):
            raise OSError(259, 'No more data')
        val = vals[i][1]
        return vals[i][0], val, self.QueryValueEx(key, vals[i][0])[1]

    def EnumKey(self, key, i):
        pre = key.path.lower() + '\\'
        subs = [p for k, (p, _v) in self.keys.items() if k.startswith(pre) and '\\' not in k[len(pre):]]
        if i >= len(subs):
            raise OSError(259, 'No more data')
        return subs[i].rsplit('\\', 1)[1]

    def DeleteKey(self, root, sub):
        p = self._path(root, sub).lower()
        if any(k.startswith(p + '\\') for k in self.keys):
            raise PermissionError(5, 'van alkulcsa')
        del self.keys[p]
