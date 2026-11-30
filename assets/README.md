Place an optional XLSX workbook with exactly 2 sheets here.
Each sheet must contain exactly 1 embedded picture. Multiple XLSX
files are an error; temporary Excel ~$ files are ignored.

The right pane uses exactly these optional SVG filenames:
- PSD_base.svg
- 1-3-Octave_base.svg

Original XLSX is never served by HTTP. No GLB or Service Worker is required.


Scene persistence:
- scenes.json is the only JSON file in this directory.
- The application stores named viewer scenes here; do not rename it while the app is running.
- Original SVG and workbook files remain read-only.
