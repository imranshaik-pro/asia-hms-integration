# Stage 122 CPython 3.14 Linux wheel inputs

The Stage 121 Python closure now has three concrete registry-published wheel candidates. Their versions fit the pinned Frappe requirements and the artifacts target ordinary CPython 3.14 on Linux x86-64 with glibc. Release metadata supplied the filenames, tags and SHA-256 values. Wheel contents were not downloaded or executed.

| Candidate | Declared platform | SHA-256 |
| --- | --- | --- |
| duckdb 1.4.3 | cp314-cp314, manylinux_2_26 and 2_28 x86_64 | 1b35491db98ccd11d151165497c084a9d29d3dc42fc80abea2715a6c861ca43d |
| PyYAML 6.0.3 | cp314-cp314, manylinux2014, manylinux_2_17 and 2_28 x86_64 | c458b6d084f9b935061bc36216e8a69a7e293a2f1e68bf956dcd9e6cbcd143f5 |
| psycopg2-binary 2.9.11 | cp314-cp314, manylinux2014 and manylinux_2_17 x86_64 | 47f212c1d3be608a12937cc131bd85502954398aaa1320cb4c14421a0ffccf4c |

[Pinned Frappe requirements](https://github.com/frappe/frappe/blob/2fcb9397a1f1da353b21e53d2f97ec56653acd02/pyproject.toml) · [DuckDB registry files](https://pypi.org/project/duckdb/1.4.3/#files) · [PyYAML registry files](https://pypi.org/project/PyYAML/6.0.3/#files) · [psycopg2-binary registry files](https://pypi.org/project/psycopg2-binary/2.9.11/#files)

Copy these pinned references into the target input inventory only if the full resolution selects the same versions. These lines are an acquisition subset, not a transitive install lock.

```text
duckdb @ https://files.pythonhosted.org/packages/c6/5f/87e43af2e4a0135f9675449563e7c2f9b6f1fe6a2d1691c96b091f3904dd/duckdb-1.4.3-cp314-cp314-manylinux_2_26_x86_64.manylinux_2_28_x86_64.whl --hash=sha256:1b35491db98ccd11d151165497c084a9d29d3dc42fc80abea2715a6c861ca43d
PyYAML @ https://files.pythonhosted.org/packages/88/f9/16491d7ed2a919954993e48aa941b200f38040928474c9e85ea9e64222c3/pyyaml-6.0.3-cp314-cp314-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl --hash=sha256:c458b6d084f9b935061bc36216e8a69a7e293a2f1e68bf956dcd9e6cbcd143f5
psycopg2-binary @ https://files.pythonhosted.org/packages/44/d6/c8b4f53f34e295e45709b7568bf9b9407a612ea30387d35eb9fa84f269b4/psycopg2_binary-2.9.11-cp314-cp314-manylinux2014_x86_64.manylinux_2_17_x86_64.whl --hash=sha256:47f212c1d3be608a12937cc131bd85502954398aaa1320cb4c14421a0ffccf4c
```

Use the Stage 119 image digest as a candidate base. The platform tags make these inputs eligible for glibc x86-64 with CPython 3.14 and a sufficiently recent glibc. Before approval, measure the exact image's interpreter tags and glibc and inspect selected native wheel dependencies, including the MariaDB client ABI for mysqlclient and the renderer libraries. Next generate the target resolution and acquire each selected artifact by SHA-256. For offline replay, emit local filenames or version/hash requirements from that manifest, and require the complete graph and native import checks before freezing the OCI recipe.

Full Python closure, the source-built mysqlclient and pinned VCS wheels, Marley frozen root lock and mirror, exact image ABI, and reviewed recipe remain open. The prior immutable source candidates and single-root Yarn replay design are unchanged. No package installation, image pull or build occurred.
