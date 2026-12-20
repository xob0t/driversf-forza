"""Forza car -> DSF vehicle conversion: forza2dsf and its steps (materials, cockpit,
damage, glass, plates, lights, paint, cameras, engine sound)."""

# Primary body, interior and digital display budget for the 32 MiB reader.
# See research/spool-limits.md for the roster projection and in-game tests.
HD_ATLAS_SIZE = (2048, 2048)
