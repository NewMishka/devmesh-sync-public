"""Render canonical SVG to desktop PNGs and a multi-resolution Windows ICO.

Run deliberately after changing the SVG. Generated files are checked into Git;
native builds consume the same reviewed bytes rather than regenerating them.
"""
from __future__ import annotations

import os
from pathlib import Path
import struct

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt, QBuffer, QIODevice, QRectF
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parents[1]
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256, 512)


def generate():
    app = QGuiApplication.instance() or QGuiApplication([])
    source = ROOT / 'assets/branding/devmesh-sync.svg'
    renderer = QSvgRenderer(str(source))
    if not renderer.isValid():
        raise RuntimeError('Invalid canonical logo SVG')
    frames = []
    for size in SIZES:
        image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter, QRectF(0, 0, size, size))
        painter.end()
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buffer, 'PNG'):
            raise RuntimeError('Cannot render logo PNG')
        png = bytes(buffer.data())
        (source.parent / f'devmesh-sync-{size}.png').write_bytes(png)
        if size <= 256:
            frames.append((size, png))
    offset = 6 + 16 * len(frames)
    directory, images = [], []
    for size, png in frames:
        directory.append(struct.pack('<BBBBHHII', size if size < 256 else 0,
                                     size if size < 256 else 0, 0, 0, 1, 32, len(png), offset))
        images.append(png)
        offset += len(png)
    (ROOT / 'installer/devmesh.ico').write_bytes(struct.pack('<HHH', 0, 1, len(frames))
                                               + b''.join(directory) + b''.join(images))
    print(f'Rendered {len(SIZES)} PNG sizes and {len(frames)} ICO frames')


if __name__ == '__main__':
    generate()
