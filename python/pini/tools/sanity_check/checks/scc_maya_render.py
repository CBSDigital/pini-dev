"""Maya render checks."""

import logging
import re

from maya import cmds, mel
from maya.app.renderSetup.views import renderSetup

from pini import dcc, pipe
from pini.utils import single, wrap_fn, is_camel, to_camel
from pini.tools import release

from maya_pini import ref, open_maya as pom
from maya_pini.utils import (
    to_render_extn, set_render_extn, cur_renderer)

from ..core import SCFail, SCMayaCheck

_LOGGER = logging.getLogger(__name__)


class CheckLookdevAssign(SCMayaCheck):
    """Check lookdev assignments have been applied correctly.

    If a node is missing from the target reference or if the target node
    doesn't have the correct lookdev shader applied then this is flagged.
    """

    def run(self):
        """Run this check."""
        for _lookdev in dcc.find_pipe_refs(task='lookdev'):
            if (
                    not _lookdev.ref or
                    not _lookdev.output.metadata.get('shd_yml')):
                continue
            self.write_log('Checking %s', _lookdev)
            _lookdev_ref = _lookdev.ref
            _geo_ns = _lookdev_ref.namespace[:-4]
            _geo_ref = ref.find_ref(_geo_ns)
            if not _geo_ref:
                self.write_log(' - No geo ref found %s', _geo_ns)
                continue
            _shd_data = _lookdev.shd_data.get('shds', {})
            for _, _data in _shd_data.items():
                _geos = _data['geos']
                _sg = _data['shadingEngine']
                self._check_shd_assignments(
                    lookdev_ref=_lookdev_ref, geo_ref=_geo_ref, geos=_geos,
                    sg=_sg)

    def _check_shd_assignments(self, lookdev_ref, geo_ref, sg, geos):
        """Check assignments for the given lookdev.

        Args:
            lookdev_ref (CMayaShadersRef): lookdev ref
            geo_ref (CMayaRef): geometery ref
            sg (str): shading group to check
            geos (str list): geos using this shader
        """

        # Read shading group
        if sg == 'initialShadingGroup':
            return

        # Check shading group
        _node_fail = _check_lookdev_node(ref_=lookdev_ref, node=sg)
        if _node_fail:
            self.add_fail(_node_fail)
            return
        _sg = pom.CNode(lookdev_ref.to_node(sg))
        self.write_log(' - Check shading group %s', _sg)

        # Get list of assigned shapes
        _sg_tfms = set()
        _sg_items = pom.CMDS.sets(_sg, query=True) or []
        for _sg_node in _sg_items:
            self.write_log('   - Adding SG tfm %s', _sg_node)
            if _sg_node.object_type() != 'transform':
                _sg_node = _sg_node.to_parent()
                self.write_log('     - Mapped to parent %s %s', _sg_node)
            _sg_tfms.add(_sg_node)
        _sg_tfms = sorted(_sg_tfms)
        self.write_log('   - SG tfms %s', _sg_tfms)

        # Check geos have shader assigned
        for _geo in geos:

            self.write_log('   - Checking geo %s', _geo)

            # Check node exists
            _geo = geo_ref.to_node(_geo)
            try:
                _geo = pom.CNode(_geo)
            except RuntimeError:
                _msg = (
                    f'Failed to apply lookdev {lookdev_ref.namespace} to '
                    f'missing node {_geo}')
                _node = geo_ref.find_top_node(catch=True)
                self.add_fail(_msg, node=_node)
                continue

            # Check assignment
            if _geo not in _sg_tfms:
                _geo_s = _geo.to_shp(catch=True)
                if not _geo_s:
                    _msg = (
                        f'Geo "{_geo}" is missing a shape node - failed to '
                        f'apply to lookdev "{lookdev_ref.namespace}" (shading '
                        f'group "{_sg}")')
                    self.add_fail(_msg, node=_geo)
                else:
                    _msg = (
                        f'Lookdev "{lookdev_ref.namespace}" not applied to '
                        f'"{_geo}" (shading group "{_sg}")')
                    _fix = wrap_fn(cmds.sets, _geo_s, forceElement=_sg)
                    self.add_fail(_msg, node=_geo, fix=_fix)


def _check_lookdev_node(ref_, node):
    """Check a lookdev reference has a node referred to in its yaml.

    Args:
        ref_ (FileRef): lookdev ref
        node (str): required node

    Returns:
        (SCFail|None): missing node fail (if any)
    """
    _node = ref_.to_node(node)
    if cmds.objExists(_node):
        return None
    _msg = (
        f'Node {_node} is missing from the lookdev reference {ref_.namespace} '
        f'which means that there is something wrong with the publish')
    _fail = SCFail(_msg, node=ref_.ref_node)
    return _fail


class CheckAOVs(SCMayaCheck):
    """Check current scene AOVs match the job template.

    If no job AOV template has been published, the check does nothing.
    """

    profile_filter = 'shot'
    action_filter = 'render'
    task_filter = 'light'
    label = 'Check AOVs'
    sort = 40  # Before check render globals

    def run(self):
        """Run this check."""
        if not self.check_renderer():
            return
        self._aovs = pom.find_aovs()
        _ren = cur_renderer()
        if _ren == 'arnold':
            self._check_aovs_arnold()
        if _ren == 'redshift':
            self._check_aovs_rs()
        elif _ren == 'vray':
            self._check_aovs_vray()
        else:
            self.write_log('Not implemented for renderer %s', _ren)

    def _check_aovs_arnold(self):
        """Apply AOVs check for arnold."""
        self._check_for_broken_cryto_aovs()

    def _check_aovs_rs(self):
        """Apply AOVs check for redshift."""
        self._check_for_job_default_aovs_rs()

    def _check_aovs_vray(self):
        """Apply AOVs check for vray."""

        _req_aovs = self.settings.get('aovs', [])
        self.write_log('Required AOVs %s', _req_aovs)

        # Check aovs
        _aovs = sorted({_aov.aov for _aov in pom.find_aovs()})
        self.write_log('Cur AOVs %s', _req_aovs)
        for _aov in _req_aovs:
            _vr_name = {
                'Depth': 'zdepth',
                'Diffuse Lighting': 'diffuse',
                'Emission': 'selfIllum',
                'Global Illumination': 'gi',
                'Normals': 'normals',
                'Reflections': 'reflect',
                'Refractions': 'refract',
                'Shadows': 'shadow',
                'Specular Lighting': 'specular',
                'World Position': 'samplerInfo',
            }.get(_aov, to_camel(_aov))
            self.write_log('check %s -> %s', _aov, _vr_name)
            if _vr_name not in _aovs:
                self.add_fail(
                    f'Missing vray {_aov} AOV',
                    fix=wrap_fn(pom.create_aov, type_=_vr_name))

        # Check no anti-aliasing on depth
        if cmds.objExists("vrayRE_Z_depth"):
            _fail = (
                'The Z-Depth render element has filtering (anti-aliasing) '
                'enabled. This should be disabled for correct depth output.')
            self.check_attr(
                'vrayRE_Z_depth.vray_filtering_zdepth', 0, fail=_fail)

    def _check_for_job_default_aovs_rs(self):
        """Check scene AOVs match job defaults (if available)."""
        self.write_log('Check settings for AOVs')

        _req_aovs = self.settings.get('aovs', [])
        self.write_log('Required AOVs %s', _req_aovs)

        _cur_aovs = [_aov.plug['aovType'].get_val() for _aov in self._aovs]
        self.write_log('Cur AOVs %s', _cur_aovs)

        for _aov in _req_aovs:
            if _aov in _cur_aovs:
                continue
            _msg = f'AOV "{_aov}" is missing from the scene'
            _fix = wrap_fn(pom.create_aov, _aov)
            self.add_fail(_msg, fix=_fix)

    def _check_for_broken_cryto_aovs(self):
        """Check for broken cryto AOVs."""
        self.write_log('Check for broken cryto AOVs')

        # Find crypto aovs to check
        _aovs = [_aov for _aov in self._aovs
                 if _aov.plug['aovType'].get_val().startswith('crypto_')]
        self.write_log(' - AOVs %s', _aovs)
        if not _aovs:
            self.write_log(' - Nothing to check')
            return

        # Find shader
        _shds = pom.find_nodes(type_='cryptomatte')
        self.write_log(
            ' - cryptomatte shaders: %s', [str(_shd) for _shd in _shds])
        if len(_shds) > 1:
            _msg = 'Too many crypto shaders (see log for details)'
            self.add_fail(_msg)
            return
        if not _shds:
            _msg = 'Missing cryptomatte shader'
            _fix = wrap_fn(pom.CMDS.shadingNode, 'cryptomatte', asShader=True)
            self.add_fail(_msg, fix=_fix)
            return
        _shd = single(_shds)
        _shd_col = _shd.plug['outColor']
        self.write_log(' - cryptomatte shader: %s %s', _shd, _shd_col)

        # Check connections
        for _aov in _aovs:
            self.write_log(' - checking aov: %s', _aov)
            _shd_plug = _aov.plug['defaultValue']
            if not _shd_plug.find_incoming():
                _aov_name = _aov.plug['name'].get_val()
                _msg = f'AOV "{_aov_name}" not connected to shader "{_shd}"'
                _fix = wrap_fn(_shd_col.connect, _shd_plug)
                self.add_fail(_msg, fix=_fix, node=_aov)


class CheckCustomAovConnections(SCMayaCheck):
    """Check custom AOV assignments.

    Checks the names of the custom AOV connections to each shading group
    matches the name of the AOV in the lookdev scene.
    """

    label = 'Check custom AOV connections'

    def run(self):
        """Run this check."""
        for _lookdev in dcc.find_pipe_refs(task='lookdev'):
            if (
                    not _lookdev.ref or
                    not _lookdev.output.metadata.get('shd_yml')):
                continue
            self.write_log('Checking %s', _lookdev)
            _ref = _lookdev.ref
            _custom_aovs = _lookdev.shd_data.get('custom_aovs', [])
            for _src, _aov in _custom_aovs:

                # Check node
                _node_fail = _check_lookdev_node(ref_=_ref, node=_src)
                if _node_fail:
                    self.add_fail(_node_fail)
                    continue

                _src = pom.CPlug(_ref.to_plug(_src))
                self._check_custom_aov(src=_src, aov=_aov)

    def _check_custom_aov(self, src, aov):
        """Check the given custom AOV setting from the lookdev scene.

        Args:
            src (str): plug being applied to custom AOV list
            aov (str): name of AOV which it was applied to
        """
        _LOGGER.debug('CHECK CUSTOM AOV %s %s', src, aov)
        self.write_log('   - AOV %s %s', src, aov)

        # Read current custom AOV connection
        _cur_trg = single(
            src.find_outgoing(type_='shadingEngine'), catch=True)
        if not _cur_trg:
            return

        # Read name of current AOV
        _LOGGER.debug(' - CUR TRG %s %s', _cur_trg, type(_cur_trg))
        _tokens = re.split(r'[\[\]]', str(_cur_trg))
        _LOGGER.debug(' - TOKENS %s', _tokens)
        _, _idx, _ = _tokens
        _idx = int(_idx)
        _sg = pom.to_node(_cur_trg)
        _name_attr = _sg.to_attr(
            f'aiCustomAOVs[{_idx:d}].aovName')
        _cur_aov = cmds.getAttr(_name_attr)
        if _cur_aov == aov:
            self.write_log(' - connected correctly')
            return

        # Find correct connection index
        _idxs = []
        for _idx in cmds.getAttr(
                _sg.to_plug('aiCustomAOVs'), multiIndices=True):
            _name_attr = _sg.to_attr(
                f'aiCustomAOVs[{_idx:d}].aovName')
            _name = cmds.getAttr(_name_attr)
            if _name == aov:
                _idxs.append(_idx)
        _idx = single(_idxs, catch=True)
        if not _idx:
            _msg = (
                f'Custom AOV {aov} is wrongly connected to {_cur_aov} in '
                f'{_sg} - no {aov} AOV was found to connect to')
            self.add_fail(_msg, node=_sg)
            return

        # Build fix with new target
        _new_trg = _sg.to_attr(f'aiCustomAOVs[{_idx:d}].aovInput')
        _cur_conn = src, _cur_trg
        _new_conn = src, _new_trg
        _msg = f'Custom AOV {aov} is wrongly connected to {_cur_aov} in {_sg}'
        _fix = wrap_fn(
            _fix_bad_aov_conn, disconnect=_cur_conn, connect=_new_conn)
        self.add_fail(_msg, node=_sg, fix=_fix)


def _fix_bad_aov_conn(disconnect, connect):
    """Fix bad a bad AOV connection.

    Args:
        disconnect (tuple): connection to break
        connect (tuple): connection to build
    """
    cmds.disconnectAttr(*disconnect)
    cmds.connectAttr(*connect)


class CheckRenderGlobals(SCMayaCheck):
    """Check render format is exr."""

    task_filter = 'lighting lookdev fx'
    depends_on = (CheckAOVs, )

    def run(self, img_fmt='exr'):
        """Run this check.

        Args:
            img_fmt (str): image format to check

        Returns:
            (bool): whether check completed successfully
        """
        _ren = cur_renderer()

        self.check_cur_work()
        self.check_renderer()
        self._check_renderer_ver()

        self.write_log('renderer %s', _ren)

        # Check renderer
        _rens = dcc.allowed_renderers()
        self.write_log('allowed renderers %s %d', _rens, _ren in _rens)
        if _ren not in _rens:
            self.add_fail(
                f'Current renderer "{_ren}" is not supported in this pipeline')
            return False

        _mblur = pipe.cur_entity().profile == 'shot'

        # Apply checks by renderer
        _attrs_to_check = []
        if _ren == 'arnold' and 'arnold' in dcc.allowed_renderers():
            if not cmds.objExists('defaultArnoldDriver'):
                _msg = (
                    'Missing defaultArnoldDriver - try opening render globals')
                self.add_fail(_msg)
            else:
                _attrs_to_check += [
                    ('defaultArnoldDriver.mergeAOVs', True),
                    ('defaultArnoldDriver.exrTiled', False),
                    ('defaultArnoldDriver.halfPrecision', True)]

        elif _ren == 'redshift':
            _attrs_to_check += [
                ('redshiftOptions.exrForceMultilayer', True),
                ('redshiftOptions.exrMultipart', True),
                ('redshiftOptions.motionBlurEnable', _mblur),
                ('rsAov_Depth.setEnvironmentRaysToBlack', True),
            ]
            if _mblur:
                _attrs_to_check += [
                    ('redshiftOptions.motionBlurFrameDuration', 1),
                    ('redshiftOptions.motionBlurShutterStart', 0.25),
                ]

            self._rs_check_for_bad_tags()

        elif _ren == 'vray':
            if _mblur:
                _attrs_to_check += [
                    ('vraySettings.cam_mbOn', True),
                    ('vraySettings.cam_mbCameraMotionBlur', True),
                    ('vraySettings.cam_mbDuration', 0.5),
                    ('vraySettings.cam_mbIntervalCenter', 0),
                ]

        # Check render format
        _fmt = to_render_extn()
        self.write_log('check format %s', _fmt)
        if _fmt != img_fmt:
            if not self._check_render_globals():
                return False
            _fix = wrap_fn(set_render_extn, img_fmt)
            _msg = (
                f'Image format is not "{img_fmt}" (currently set to "{_fmt}")')
            self.add_fail(_msg, fix=_fix)

        # Apply attr checks
        for _attr, _val in _attrs_to_check:
            self.check_attr(_attr, _val, catch=True)

        return not self.fails

    def _check_render_globals(self):
        """Check redshift globals have been initialised.

        If they haven't then image format update callbacks will fail.

        Returns:
            (bool): whether globals have been initialised
        """
        _ren = cur_renderer()
        if _ren != 'redshift':
            return True
        try:
            mel.eval('redshiftImageFormatChanged')
        except RuntimeError:
            pass
        else:
            return True
        self.add_fail(
            'Redshift render globals need to be set up by opening render '
            'globals window',
            fix=_init_render_globals)
        return False

    def _check_renderer_ver(self):
        """Check renderer version."""
        _ren = cur_renderer()
        self.write_log('check renderer ver %s', _ren)
        _min_ver = self.settings.get(_ren, {}).get('min_ver')
        if not _min_ver:
            self.write_log(' - no min ver found')
            return
        _min_ver = release.PRVersion(_min_ver)
        self.write_log(' - min ver %s', _min_ver)
        if _ren == 'vray':
            _cur_ver = release.PRVersion(cmds.vray('version'))
        else:
            raise NotImplementedError(_ren)
        self.write_log(' - cur ver %s', _cur_ver)
        if _cur_ver < _min_ver:
            self.add_fail(
                f'Current {_ren} version {_cur_ver.to_str()} is less than '
                f'studio minimum {_min_ver.to_str()} and should be updated')

    def _rs_check_for_bad_tags(self):
        """Check for bad tags in redshift render.

        If the tag contains certain words that redshift uses for parsing
        paths (eg. "Layer"), then it can cause a render to error when it
        writes out the Cryptomatte pass, with a message saying that the
        file is already being written to by another process.
        """
        _work = pipe.cur_work()
        for _word in ['Layer', 'Lights']:
            self.write_log('check tag for word %s', _word)
            if _word in _work.tag:
                self.add_fail(
                    f'Your work file tag "{_work.tag}" includes the word '
                    f'"{_word}" which causes a bug in redshift, causing it '
                    'to error when writing out Cryptomatte AOVs for passes '
                    'with underscores in their name.')
                return


def _init_render_globals():
    """Pop open render globals window and then close it."""
    mel.eval('unifiedRenderGlobalsWindow')
    _close_window = wrap_fn(cmds.deleteUI, 'unifiedRenderGlobalsWindow')
    cmds.evalDeferred(_close_window, lowestPriority=True)


class CheckRenderLayers(SCMayaCheck):
    """Check current scene render layers."""

    task_filter = 'lighting model lookdev'

    def __init__(self, *args, **kwargs):
        """Constructor."""
        super().__init__(*args, **kwargs)

        # Setup prefixes
        _prefixes = {'bty', 'mte', 'sdw', 'ref', 'utl'}
        _prefixes |= set(self.settings.get('add_prefixes', []))
        _prefixes = sorted(_prefixes)
        self.prefixes = _prefixes

    def run(self):
        """Run this check."""
        self.write_log(' - prefixes %s', self.prefixes)
        _exp = dcc.find_exporter('FarmRender', catch=True)
        for _lyr in pom.find_render_layers():
            self.write_log('Checking %s pass=%s', _lyr, _lyr.pass_name)

            if _lyr.pass_name == 'masterLayer':
                continue

            _pass = _exp.find_pass(_lyr) if _exp else None
            if '_' in _lyr.pass_name:
                _prefix, _suffix = _lyr.pass_name.split('_', 1)
            else:
                _prefix, _suffix = _lyr.pass_name, None

            # Check prefix
            if _prefix not in self.prefixes:
                _prefixes_s = str(self.prefixes).strip('[]')
                _msg = (
                    f'Render layer "{_lyr.pass_name}" has prefix "{_prefix}" '
                    f'which is not in the list of approved prefixes: '
                    f'{_prefixes_s}')
                _fail = SCFail(_msg)
                if not self.parent_ui.isModal():
                    _fail.add_action('Open layers', renderSetup.createUI)
                if _pass:
                    _fail.add_action(
                        'Rename', wrap_fn(_pass.rename, parent=self.parent_ui),
                        is_fix=True)
                self.add_fail(_fail)
                continue

            # Check suffix
            if _suffix and not is_camel(_suffix):
                _new_suffix = to_camel(_suffix)
                _new_name = f'{_prefix}_{_new_suffix}'
                _msg = (
                    f'Render layer "{_lyr.pass_name}" has suffix "{_suffix}" '
                    f'which is not camel case (should be "{_new_name}")')
                _fail = SCFail(_msg)
                if not self.parent_ui.isModal():
                    _fail.add_action('Open layers', renderSetup.createUI)
                if _pass:
                    _fail.add_action(
                        'Rename', wrap_fn(_pass.rename, parent=self.parent_ui),
                        is_fix=True)
                _fail.add_action(
                    'Fix', wrap_fn(_lyr.rename, _new_name),
                    is_fix=True)
                self.add_fail(_fail)
                continue

            # Check output path
            _out = _pass.to_output()
            self.write_log(' - out %d %s', len(_out.path), _out)
            self.check_path_len(
                _out, output_name=_lyr.pass_name, exp_name=_lyr.pass_name,
                exp_type='renderLayer', desc='pass name', rename=_pass.rename)


class CheckOverscan(SCMayaCheck):
    """Check overscan settings are applied."""

    task_filter = 'lighting'
    enabled = False

    def run(self):
        """Run this check."""
        _shot = pipe.cur_shot()
        self.write_log('shot %s', _shot)
        _overscan = float(_shot.settings.get('overscan', 0) or 0)
        self.write_log('overscan %s', _shot)
        assert isinstance(_overscan, float)
        _ren = cur_renderer()
        self.write_log('renderer %s', _ren)
        _cam = pom.find_render_cam()
        self.write_log('cam %s', _cam)

        if _ren == 'redshift':
            self.check_attr(_cam.shp.plug['panZoomEnabled'], False)
            self.check_attr(_cam.shp.plug['zoom'], 1)
            self.check_attr('redshiftOptions.overscanType', 2)
            self.check_attr('redshiftOptions.overscanX', _overscan)
            self.check_attr('redshiftOptions.overscanY', _overscan)
        else:
            self.write_log('renderer not implemented')


def _find_colspace(name, spaces=None):
    """Find a colspace matching the given name.

    Args:
        name (str): name to search for
        spaces (str list): valid colorspaces

    Returns:
        (str): name of matching colorspace
    """
    _spaces = spaces or sorted(cmds.colorManagementPrefs(
        query=True, inputSpaceNames=True))
    if name in _spaces:
        return name
    raise ValueError(name)


class FixBrokenColspaces(SCMayaCheck):
    """Tests file/imagePlane nodes for broken colorspaces."""

    def run(self):
        """Run this check."""
        _spaces = sorted(cmds.colorManagementPrefs(
            query=True, inputSpaceNames=True))

        for _ref in ref.find_attr_refs(types=['file', 'imagePlane']):

            _node = pom.CNode(_ref.node)

            _plug = _node.plug['colorSpace']
            _cur_space = _plug.get_val()
            self.write_log('checking file %s %s', _ref, _cur_space)
            if _cur_space in _spaces:
                continue
            self.write_log(' - broken file %s', _ref.path)

            _tokens = re.split('[_.]', _ref.path.base)
            self.write_log(' - tokens %s', _tokens)

            if _ref.path.extn == 'exr':
                _match = 'ACEScg'
            elif 'BC' in _tokens:
                _match = 'sRGB - Texture'
            else:
                _match = 'Raw'
            _apply_space = _find_colspace(_match, spaces=_spaces)
            _type = _node.object_type()
            self.add_fail(
                f'Node "{_node}" '
                f'referencing "{_ref.path.filename}" '
                f'has broken colspace "{_cur_space}" when it '
                f'should be "{_apply_space}"', node=_node,
                fix=wrap_fn(_plug.set_val, _apply_space))
