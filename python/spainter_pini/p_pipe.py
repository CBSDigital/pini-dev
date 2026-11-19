"""Pipeline tools for substance painter."""

import ctypes
import logging
import math
import os
import re
import sys

from ctypes import wintypes

import substance_painter

from pini import qt, pipe
from pini.qt import QtCore, QtWidgets, QtGui
from pini.utils import File, Dir, abs_path, single

_LOGGER = logging.getLogger(__name__)

if not hasattr(sys, 'PINI_SPAINTER_EXPORT_PRESETS'):
    sys.PINI_SPAINTER_EXPORT_PRESETS = set()


def _exec_export_textures(pub_dir, cfg, browser=False, force=False):
    """Execute texture export.

    Args:
        pub_dir (Dir): publish dir
        cfg (dict): export config
        browser (bool): open export folder in brower
        force (bool): replace existing without confirmation

    Returns:
        (dict): export result
    """

    pub_dir.mkdir()
    pub_dir.flush(force=force)
    if browser:
        assert pub_dir.exists()
        pub_dir.browser()
    _result = substance_painter.export.export_project_textures(cfg)
    if _result.status != substance_painter.export.ExportStatus.Success:
        _LOGGER.error(' - EXPORT ERROR %s', _result.message)
        raise RuntimeError('Export textures failed')

    return _result


def export_textures(
        work=None, browser=False, extn='png', res=4096, sets=None,
        progress=None, preset=None, force=False):
    """Export textures from current scene.

    Args:
        work (CCPWork): work file
        browser (bool): open export folder in brower
        extn (str): texture image format
        res (int): texture size (in pixels)
        sets (str list): export only the given texture sets
        progress (ProgressDialog): progress bar
        preset (str): apply export preset
        force (bool): replace existing without confirmation

    Returns:
        (CPOutput list): texture outputs
    """
    _LOGGER.info('EXPORT TEXTURES %s', sets)

    # Find text template
    _work = work or pipe.CACHE.obt_cur_work()
    assert _work
    _tmpl = to_tex_template(_work)
    _pub_dir = to_pub_dir(work=_work, template=_tmpl)
    _cfg = to_export_cfg(
        pub_dir=_pub_dir, extn=extn, res=res, sets=sets, preset=preset)
    _LOGGER.info(' - CFG %s', _cfg)

    # Run export
    _result = _exec_export_textures(
        pub_dir=_pub_dir, cfg=_cfg, browser=browser)
    if progress:
        progress.set_pc(50)
    _LOGGER.info(' - EXPORT COMPLETE')

    # Find exported textures to rename
    _to_rename = []
    _outs = []
    for _shd, _paths in _result.textures.items():
        _LOGGER.info(" - SHD %s", _shd)
        _shd, _ = _shd
        _LOGGER.info("   - SHD %s", _shd)
        for _path in _paths:
            _LOGGER.info('   - TEX FILE %s', _path)
            _src = to_tex_seq(shd=_shd, path=_path)
            _trg = to_tex_output(_src, template=_tmpl, work=_work)
            if _trg in _outs:
                _LOGGER.info('     (ALREADY HANDLED)')
                continue
            _outs.append(_trg)
            _LOGGER.info('     -> TEX OUT %s', _trg)
            _to_rename.append((_src, _trg))

    # Rename to apply naming conventions
    _LOGGER.info('APPLY RENAME')
    for _orig_seq, _out_seq in qt.progress_bar(
            _to_rename, 'Renaming {:d} texture set{}'):
        _LOGGER.info(' - RENAME %s', _orig_seq)
        _LOGGER.info('    - TARGET %s', _out_seq)
        assert _orig_seq.exists()
        _orig_seq.move_to(_out_seq)
    _LOGGER.info(' - RENAME COMPLETE')

    return sorted(_outs)


def find_export_presets():
    """Find installed export presets.

    Returns:
        (str list): presets
    """
    return sorted(sys.PINI_SPAINTER_EXPORT_PRESETS)


def install_export_preset(preset):
    """Install export preset.

    Args:
        preset (str): name of preset to install
    """
    _src = File(preset)
    _subs_home = Dir(os.environ['PINI_SPAINTER_HOME'])
    _dir = _subs_home.to_subdir('assets/export-presets')
    _trg = _dir.to_file(_src.filename)
    _LOGGER.info(' - INSTALL PRESET %s', _trg)
    _src.copy_to(_trg, force=True, verbose=False)
    sys.PINI_SPAINTER_EXPORT_PRESETS.add(f'your_assets/{_trg.base}')


def take_snapshot(file_, force=False):  # pylint: disable=too-many-statements
    """Take a snapshot of the current 3D view.

    NOTE: written by claude code.

    Args:
        file_ (str): file to write to
        force (bool): overwrite file without confirmation

    Returns:
        (File): file that was written to
    """

    def _map_to_ancestor(widget, ancestor):
        """Sum widget positions up the parent chain to an ancestor.

        Avoids QWidget.mapToGlobal, which consistently errors in painter
        (passing a QPoint into api-created widgets raises a bogus
        "already deleted") - pos() takes no args so is safe.

        Args:
            widget (QWidget): widget to map
            ancestor (QWidget): ancestor to map to

        Returns:
            (int tuple): x/y offset of widget within ancestor
        """
        _x_off = _y_off = 0
        _widget = widget
        while _widget is not None and _widget is not ancestor:
            _pos = _widget.pos()
            _x_off += _pos.x()
            _y_off += _pos.y()
            _widget = _widget.parentWidget()
        return _x_off, _y_off

    def _find_3d_view(central):
        """Find the 3d view widget within the central widget.

        The central area shows 3d/2d views side by side - the 3d view
        is taken to be the leftmost tall pane which doesn't span the
        full central width.

        Args:
            central (QWidget): main window central widget

        Returns:
            (QWidget): 3d view widget (central widget if not isolated,
                eg. in 3d-only display mode where it fills the area)
        """
        _candidates = []
        for _widget in central.findChildren(QtWidgets.QWidget):
            if not _widget.isVisible():
                continue
            _width, _height = _widget.width(), _widget.height()
            if _height < 0.5 * central.height():
                continue
            if not 0.2 * central.width() < _width < 0.9 * central.width():
                continue
            _x_off, _ = _map_to_ancestor(_widget, central)
            _candidates.append((_x_off, -_width * _height, _widget))
        if not _candidates:
            _LOGGER.info(' - NO 3D PANE ISOLATED - USING FULL CENTRAL AREA')
            return central

        _candidates.sort(key=lambda _item: (_item[0], _item[1]))
        _, _, _widget = _candidates[0]
        _LOGGER.info(
            ' - 3D VIEW %s | %s | %dx%d',
            _widget.metaObject().className(), _widget.objectName(),
            _widget.width(), _widget.height())
        return _widget

    def _grab_window_image(widget):
        """Grab a top-level window's contents via win32 PrintWindow.

        Unlike grabbing the screen, this renders the window's own
        contents so overlapping windows/dialogs are not included.

        Args:
            widget (QWidget): top-level window widget

        Returns:
            (QImage): window client area image (physical pixels)
        """
        _user32 = ctypes.windll.user32
        _gdi32 = ctypes.windll.gdi32

        _hwnd = int(widget.winId())
        _rect = wintypes.RECT()
        _user32.GetClientRect(_hwnd, ctypes.byref(_rect))
        _width = _rect.right - _rect.left
        _height = _rect.bottom - _rect.top

        _hdc_win = _user32.GetDC(_hwnd)
        _hdc_mem = _gdi32.CreateCompatibleDC(_hdc_win)
        _bitmap = _gdi32.CreateCompatibleBitmap(_hdc_win, _width, _height)
        _gdi32.SelectObject(_hdc_mem, _bitmap)

        # PW_CLIENTONLY (0x1) | PW_RENDERFULLCONTENT (0x2) - the latter
        # captures gpu-composited content (ie. the 3d viewport)
        _result = _user32.PrintWindow(_hwnd, _hdc_mem, 0x1 | 0x2)
        _LOGGER.info(' - PRINTWINDOW RESULT %d (%dx%d)',
                     _result, _width, _height)

        class _BitmapInfoHeader(ctypes.Structure):
            _fields_ = [
                ('biSize', ctypes.c_uint32),
                ('biWidth', ctypes.c_int32),
                ('biHeight', ctypes.c_int32),
                ('biPlanes', ctypes.c_uint16),
                ('biBitCount', ctypes.c_uint16),
                ('biCompression', ctypes.c_uint32),
                ('biSizeImage', ctypes.c_uint32),
                ('biXPelsPerMeter', ctypes.c_int32),
                ('biYPelsPerMeter', ctypes.c_int32),
                ('biClrUsed', ctypes.c_uint32),
                ('biClrImportant', ctypes.c_uint32)]

        _info = _BitmapInfoHeader()
        _info.biSize = ctypes.sizeof(_BitmapInfoHeader)
        _info.biWidth = _width
        _info.biHeight = -_height  # negative gives top-down row order
        _info.biPlanes = 1
        _info.biBitCount = 32
        _info.biCompression = 0  # BI_RGB

        _buf = ctypes.create_string_buffer(_width * _height * 4)
        _gdi32.GetDIBits(
            _hdc_mem, _bitmap, 0, _height, _buf, ctypes.byref(_info), 0)

        _gdi32.DeleteObject(_bitmap)
        _gdi32.DeleteDC(_hdc_mem)
        _user32.ReleaseDC(_hwnd, _hdc_win)

        return QtGui.QImage(
            _buf, _width, _height, _width * 4,
            QtGui.QImage.Format_ARGB32).copy()

    def _image_is_blank(image):
        """Test whether an image is all black (ie. capture failed).

        Args:
            image (QImage): image to test

        Returns:
            (bool): whether all sample points are black
        """
        for _x_fr in (0.2, 0.5, 0.8):
            for _y_fr in (0.2, 0.5, 0.8):
                _color = image.pixelColor(
                    int(image.width() * _x_fr), int(image.height() * _y_fr))
                if _color.value():
                    return False
        return True

    def _grab_screen_image(main):
        """Grab the main window region from the screen.

        Fallback for PrintWindow failing - requires the window to be
        visible and unobstructed.

        Args:
            main (QWidget): main window widget

        Returns:
            (QImage): window image (physical pixels)
        """
        _screen = main.screen()
        _ratio = _screen.devicePixelRatio()
        _s_geo = _screen.geometry()
        _geo = main.geometry()  # top-level so already in global coords
        _pixmap = _screen.grabWindow(0)
        _rect = QtCore.QRect(
            int((_geo.x() - _s_geo.x()) * _ratio),
            int((_geo.y() - _s_geo.y()) * _ratio),
            int(_geo.width() * _ratio),
            int(_geo.height() * _ratio))
        return _pixmap.copy(_rect).toImage()

    def _snapshot_viewport(file_):
        """Save a snapshot of the 3d view.

        Captures the painter window contents directly (via win32
        PrintWindow) so windows on top are not included, then crops
        to the 3d view.

        Args:
            file_ (str): path to save image to (eg. png/jpg)

        Returns:
            (str): path to saved image
        """
        _main = substance_painter.ui.get_main_window()
        _central = _main.centralWidget()
        _view = _find_3d_view(_central)

        _image = _grab_window_image(_main)
        if _image_is_blank(_image):
            _LOGGER.warning(
                ' - PRINTWINDOW GAVE BLANK IMAGE - FALLING BACK TO '
                'SCREEN GRAB (WINDOW MUST BE UNOBSTRUCTED)')
            _image = _grab_screen_image(_main)

        # Crop to 3d view, accounting for dpi scaling
        _ratio = _main.devicePixelRatioF()
        _x_off, _y_off = _map_to_ancestor(_view, _main)
        _rect = QtCore.QRect(
            int(_x_off * _ratio), int(_y_off * _ratio),
            int(_view.width() * _ratio), int(_view.height() * _ratio))
        _image = _image.copy(_rect)

        # Crop to centred square
        _side = min(_image.width(), _image.height())
        _sq_rect = QtCore.QRect(
            (_image.width() - _side) // 2,
            (_image.height() - _side) // 2,
            _side, _side)
        _image = _image.copy(_sq_rect)

        if not _image.save(file_):
            raise RuntimeError(f'Failed to save snapshot {file_}')
        _LOGGER.info(' - SAVED SNAPSHOT %s', file_)
        return file_

    _file = File(file_)
    _file.test_dir()
    _file.delete(force=force)
    assert not _file.exists()
    _snapshot_viewport(_file.path)
    assert _file.exists()

    return _file


def to_export_cfg(pub_dir=None, extn='png', preset=None, res=4096, sets=None):
    """Build export config dict.

    Args:
        pub_dir (Dir): publish dir
        extn (str): export format
        preset (str): export preset url
        res (int): export size (in pixels)
        sets (str list): export only the given texture sets

    Returns:
        (dict): export config
    """
    _pub_dir = pub_dir or to_pub_dir()

    # Determine preset
    _preset_url = preset
    if not _preset_url:
        _preset_url = os.environ.get('PINI_SPAINTER_EXPORT_PRESET')
    if not _preset_url:
        _preset_url = "starter_assets/PBR Metallic Roughness"
    _LOGGER.info(' - EXPORT PRESET %s', _preset_url)
    _ctx, _name = _preset_url.split('/')
    _preset = substance_painter.resource.ResourceID(
        context=_ctx, name=_name)

    _shds = []
    _export_list = []
    for _shd in substance_painter.textureset.all_texture_sets():
        if sets and _shd.name not in sets:
            continue
        _shds.append(_shd)
        _export_list.append({"rootPath": _shd.name})

    _cfg = {
        "exportShaderParams": False,
        "exportPath": _pub_dir.path,
        "defaultExportPreset": _preset.url(),
        "exportList": _export_list,
        "exportParameters": [{
            "parameters": {
                "fileFormat": extn,
                "dithering": True,
                "paddingAlgorithm": "infinite",
                'sizeLog2': int(math.log2(res)),
            }}]}

    return _cfg


def to_export_data(preset=None, sets=None, res=4096):
    """Build dict of export data for the current scene.

    Args:
        preset (str): apply export preset
        sets (str list): export only these sets
        res (int): export size (in pixels)

    Returns:
        (dict): texture set / list of export files data
    """
    _pub_dir = Dir(abs_path('~/tmp'))
    _cfg = to_export_cfg(
        _pub_dir, extn='png', preset=preset, res=res)
    _parms = single(_cfg['exportParameters'])['parameters']
    _res = 2 ** _parms['sizeLog2']
    _sets = [_item['rootPath'] for _item in _cfg['exportList']]

    # Read per map settings (eg. bit depth) from preset
    _maps = _read_preset_maps(_cfg['defaultExportPreset'])

    # Build export data
    _raw_exports = substance_painter.export.list_project_textures(_cfg)
    _exports = {}
    for _set in _sets:
        if sets and _set not in sets:
            continue
        _files = _raw_exports[(_set, '')]
        _data = []
        for _file in _files:
            _file = File(_file)
            _map = _to_file_map(_file, maps=_maps, set_=_set)
            _bits = _map['parameters'].get('bitDepth') if _map else None
            _data.append({
                'filename': _file.filename,
                'res': _res,
                'bits': _bits})
        _exports[_set] = _data

    return _exports


def _read_preset_maps(url):
    """Read output map data from the given export preset.

    Each map is a dict with fileName/channels/parameters keys, where
    parameters may contain bitDepth/fileFormat/dithering overrides.

    Args:
        url (str): export preset url

    Returns:
        (dict list): output maps (empty if preset could not be read)
    """
    _rid = substance_painter.resource.ResourceID.from_url(url)
    try:
        _preset = substance_painter.export.ResourceExportPreset(_rid)
        _maps = _preset.list_output_maps()
    except (ValueError, AttributeError) as _exc:
        _LOGGER.warning(' - FAILED TO READ PRESET MAPS %s %s', url, _exc)
        return []
    for _map in _maps:
        _LOGGER.debug(
            ' - PRESET MAP %s %s', _map['fileName'], _map.get('parameters'))
    return _maps


def _to_file_map(file_, maps, set_):
    """Find the preset output map which generated the given file.

    Preset file names are patterns (eg. T_$textureSet_N.($udim)), where
    $tokens are substituted and bracketed sections are optional.

    Args:
        file_ (File): exported texture file
        maps (dict list): preset output maps
        set_ (str): texture set name

    Returns:
        (dict|None): matching output map (if any)
    """
    for _map in maps:
        _pattern = _to_map_pattern(_map['fileName'], set_=set_)
        if re.fullmatch(_pattern, file_.base):
            return _map
    _LOGGER.debug(' - NO PRESET MAP MATCHED %s', file_.filename)
    return None


def _to_map_pattern(name, set_=None):
    """Convert a preset output map file name to a regex pattern.

    $textureSet matches the given set name (or any text), $udim matches
    four digits and other $tokens match any text. Balanced brackets
    denote optional sections. Unbalanced brackets (eg. a typo in the
    preset) are treated as literal characters.

    Args:
        name (str): output map file name (eg. T_$textureSet_N.($udim))
        set_ (str): texture set name

    Returns:
        (str): regex pattern
    """
    _tokens = {
        'textureSet': re.escape(set_) if set_ else '.+?',
        'udim': r'\d{4}'}

    # Find balanced bracket pairs
    _pairs = {}
    _stack = []
    for _idx, _chr in enumerate(name):
        if _chr == '(':
            _stack.append(_idx)
        elif _chr == ')' and _stack:
            _pairs[_stack.pop()] = _idx
    _groups = set(_pairs) | set(_pairs.values())

    # Build pattern
    _pattern = ''
    _idx = 0
    while _idx < len(name):
        _chr = name[_idx]
        if _chr == '$':
            _match = re.match(r'\$([A-Za-z]+)', name[_idx:])
            _pattern += _tokens.get(_match.group(1), '.+?')
            _idx += len(_match.group(0))
            continue
        if _idx in _groups:
            _pattern += '(?:' if _chr == '(' else ')?'
        else:
            _pattern += re.escape(_chr)
        _idx += 1

    return _pattern


def to_pub_dir(work=None, template=None):
    """Obtain publish dir for the given work file.

    NOTE: substance texture export handle see // mounts

    Args:
        work (CCPWork): work file
        template (CPTemplate): texture file template

    Returns:
        (Dir): publish dir
    """
    _work = work or pipe.cur_work()
    _tmpl = template or to_tex_template(work=_work)
    _pub_dir = _work.to_output(
        _tmpl, output_name='null', output_type='C',
        udim_u='10', udim_v='01', extn='png').to_dir()
    _LOGGER.info(" - PUB DIR %s", _pub_dir)
    _pub_dir = Dir(abs_path(_pub_dir, mode='drive'))
    assert not _pub_dir.path.startswith('//')
    return _pub_dir


def to_tex_template(work=None):
    """Obtain texture export template.

    Args:
        work (CPWork): work file

    Returns:
        (CPTemplate): template
    """
    _work = work or pipe.cur_work()
    _tmpl_name = 'texture_seq'
    _tmpl = _work.job.find_template(_tmpl_name, dcc_='spainter', catch=True)
    if not _tmpl:
        raise RuntimeError(
            f'No "{_tmpl_name}" template found in job "{_work.job.name}" - '
            'unable to export textures')
    return _tmpl


def to_tex_output(seq, work=None, template=None):
    """Get a texture output from the spainter export seq.

    Args:
        seq (Seq): texture sequence exported from substance
        work (CPWork): work file
        template (CPTemplate): texture template

    Returns:
        (CPOutput): texture output
    """
    _LOGGER.debug('TO TEX OUTPUT %s', seq)

    _work = work or pipe.CACHE.cur_work
    _tmpl = template or to_tex_template(_work)
    _tokens = seq.chan.split('_')

    _chan = ''.join(_chr for _chr in seq.chan if _chr.isupper())

    # Add bits token
    _bits_token = single([
        _token for _token in _tokens
        if _token.endswith('bit') and
        _token[:-3].isdigit()], catch=True)
    if _bits_token:
        _chan += f'_{_bits_token}'

    _tex_seq = _work.to_output(
        _tmpl, output_name=seq.shd, output_type=_chan, extn=seq.extn)

    return _tex_seq


def to_tex_seq(shd, path):
    """Determine texture export sequence from the path to one of its files.

    Args:
        shd (str): name of texture set being exported
        path (str): path to output file

    Returns:
        (Seq): export sequence
    """
    _LOGGER.debug('TO TEX SEQ %s %s', shd, path)

    # Parse filename
    _orig_file = File(abs_path(path))
    _orig_root, _suffix = _orig_file.filename.split(f'_{shd}_')
    _LOGGER.debug('  - ROOT / SUFFIX %s %s', _orig_root, _suffix)

    # Handle udim option disabled
    if _suffix.count('.') < 2:
        # _chan_l, _extn = _suffix.rsplit('.', 2)
        raise RuntimeError(f'Failed to find UDIM in path {path}')

    _chan, _udim, _extn = _suffix.rsplit('.', 2)
    _seq_filename = f'{_orig_root}_{shd}_{_chan}.<UDIM>.{_orig_file.extn}'
    _LOGGER.debug(' - SEQ FILENAME %s', _seq_filename)
    _seq = _orig_file.to_dir().to_seq(_seq_filename)

    assert _seq[int(_udim)] == abs_path(path), (
        f'Bad seq path {_seq[int(_udim)]}')
    assert len(_udim) == 4
    assert _udim.isdigit()

    # Embed metadata
    _seq.chan = _chan
    _seq.shd = shd

    return _seq
