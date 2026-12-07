"""
Ansible content bundled with keystone: playbooks, roles and inventory. Contains no Python code.

This file makes `keystone.ansible` a regular package instead of a namespace package. `runner.py` locates the content
with `importlib.resources.as_file(files("keystone.ansible"))`: for a namespace package that returns a
`MultiplexedPath`, which `as_file` copies to a temporary directory on every run. A regular package resolves to the
installed directory, so the playbooks run in place.
"""
