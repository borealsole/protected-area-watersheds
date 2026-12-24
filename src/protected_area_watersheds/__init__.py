"""Watersheds of the protected sites (SPA, SAC, Ramsar and SSSI) of England, Wales and Scotland.

Run ``python -m protected_area_watersheds.workflow REGION`` for the whole pipeline.  The modules,
in the order that it uses them:

* :mod:`.workflow`: the driver: runs every stage below in order, and resumes after a stop.
* The 50 m stage: :mod:`.cli`, :mod:`.pipeline`; :mod:`.regions` (extents and data per country),
  :mod:`.sources` and :mod:`.sites` (downloads, protected sites), :mod:`.dem` (terrain grid),
  :mod:`.hydrology` (flow directions), :mod:`.estuaries`, :mod:`.marine` and :mod:`.plume`
  (where rivers go beyond their mouths), :mod:`.watersheds` (the tracing).
* The 1 m stage: :mod:`.refine`; :mod:`.dtm_sources` (which LIDAR covers which tile),
  :mod:`.lidar_dtm` (conditioning), :mod:`.lidar_bands` (labelling), :mod:`.culverts`.
* The floodplain stage: :mod:`.floodplain` (rivers that flood a site from beside it) and
  :mod:`.stranded` (land cut off from its site).
* The results: :mod:`.publish` (layers and metadata), :mod:`.provenance` (inputs and software),
  :mod:`.check` (checks and comparisons).

:mod:`.lidar` reads the EA's private flow grids for the experiments in ``scripts/``; the
pipeline does not use it.
"""

__version__ = "0.1.0"
