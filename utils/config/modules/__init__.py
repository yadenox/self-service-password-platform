"""Configuration modules shipped with the application.

Each module may declare CONFIG_EXTENSION and optional MODULE_METADATA.
The latter identifies the installed version, required module names and
conflicting module names. Dependencies must load successfully. Conflicts
apply where both modules have configuration for the same directory realm.

Keep declarations importable before Django initializes its apps or connects
to the database.
"""
