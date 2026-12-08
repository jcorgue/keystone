"""
Templates of the config repo `keystone init` generates: the manifest and a host's two specs. Contains no Python code.

The documented format of a config repo lives here and nowhere else. `scaffold.py` fills the `$placeholders` with
`string.Template`; a literal `$` is written `$$`. This file makes `keystone.templates` a regular package, like
`keystone.ansible`.
"""
