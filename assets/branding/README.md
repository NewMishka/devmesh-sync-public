# DevMesh Sync — logo

The logo shows two project folders connected by opposing synchronization arrows.

`devmesh-sync.svg` is the source vector asset,
with transparent outer corners and the existing Calm Center palette:
emerald `#087F74`, mint `#78D9BC`, deep green `#151D1A`, offwhite `#F5F7F6`.
The logo stays the same in both application themes.

`installer/create_branding_assets.py` renders the committed PNG sizes and
the multi-frame `installer/devmesh.ico`. Run it deliberately when the SVG
changes. Builds consume reviewed assets without regenerating them.

Windows uses the ICO for the executable and setup program; application
windows use the PNG family. Ubuntu installs the SVG and PNG sizes into the
hicolor icon theme. The portable launchers reference the same assets.
