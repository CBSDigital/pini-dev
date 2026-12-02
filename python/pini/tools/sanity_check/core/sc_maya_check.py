"""Tools for managing the maya sanity check object.

TODO:
 - Move PINI_SANITY_CHECK_GEO_SUFFIX to settings
"""

import copy
import logging
import os

from maya import cmds

from pini.utils import wrap_fn, check_heart, single

from maya_pini import open_maya as pom, m_pipe
from maya_pini.utils import to_shps, cur_renderer, to_unique, to_clean

from . import sc_check
from .. import utils

_LOGGER = logging.getLogger(__name__)


class SCMayaCheck(sc_check.SCCheck):
    """Base class for any maya check.

    This adds a check shape method, so allow shape naming fails to be shared
    across muliple checks.
    """

    _checked_shps = None
    _ignore_names = None
    _start_idxs = None

    def reset(self):
        """Reset this check."""
        super().reset()

        self._checked_shps = set()
        self._ignore_names = []
        self._start_idxs = {}

    def check_attr(self, attr, val, fail=None, create=False, catch=False):
        """Check a attribute has the given value.

        Args:
            attr (str): attribute to check
            val (any): expected value
            fail (str): override fail message
            create (bool): allow the attribute to be created if it
                doesn't exist
            catch (bool): no error if attr missing
        """
        if create and not cmds.objExists(attr):

            _node_s, _attr = str(attr).split('.')
            _node = pom.CNode(_node_s)
            _fix = wrap_fn(_node.add_attr, _attr, val)

        else:

            # Build plug
            try:
                _plug = pom.CPlug(attr)
            except RuntimeError as _exc:
                if catch:
                    self.write_log('Missing attr %s', attr)
                    return
                raise _exc

            _cur_val = _plug.get_val()
            _type = _plug.get_type()
            if _type in ('float3', ):
                _cur_val = single(_cur_val)
            _passed = _cur_val == val
            self.write_log(
                ' - check setting %s == %s (cur_val=%s) passed=%d',
                attr, val, _cur_val, _passed)
            if _passed:
                return
            _fix = wrap_fn(_plug.set_val, val)
            _node = _plug.node

        _msg = fail or f'Attribute "{attr}" is not set to "{val}"'
        self.add_fail(_msg, fix=_fix, node=_node)

    def check_geo_naming(self, geo, rename=None):
        """Check naming of geometry nodes.

        Args:
            geo (str): geo to check
            rename (fn): override rename func

        Returns:
            (bool): whether check passed
        """
        _name = to_clean(geo)
        _geo_suffix = os.environ.get('PINI_SANITY_CHECK_GEO_SUFFIX', 'GEO')
        if _name.endswith(f'_{_geo_suffix}') or _name == _geo_suffix:
            return True

        _msg, _fix, _suggestion = utils.fix_node_suffix(
            node=geo, suffix=f'_{_geo_suffix}',
            alts=['_Geo', '_GEO', '_geo', '_geom'], type_='geo',
            ignore=self._ignore_names, start_idxs=self._start_idxs,
            rename=rename)
        self._ignore_names.append(_suggestion)
        self.add_fail(_msg, node=geo, fix=_fix)
        return False

    def check_opt_var(self, flag, val, type_='float', category=None):
        """Check an optionVar setting.

        Args:
            flag (str): name of optionVar to check (eg. playbackMaxDefault)
            val (any): value to assert
            type_ (str): force var type
            category (str): optionVar category (eg. Animation)
        """

        # Read value
        _cur_val = cmds.optionVar(query=flag)
        if val == _cur_val:
            return

        # Build kwargs
        _type = type_
        if not _type:
            _type = type(val).__name__
        _kwargs = {}
        if category:
            _kwargs['category'] = category
        _kwargs = {f'{_type}Value': (flag, val)}
        if category:
            _kwargs['category'] = category

        # Add fail
        _fix = wrap_fn(cmds.optionVar, **_kwargs)
        self.add_fail(
            f'The optionVar setting "{flag}" is not {val} (currently set '
            f'to {_cur_val})', fix=_fix)

    def check_pref(
            self, func, flag, val, fail=None, elem=None, use_edit=True,
            **kwargs):
        """Check a preference is set to the given value.

        Args:
            func (fn): maya.cmds function to query/edit
            flag (str): name of flag to read
            val (any): required value for preference
            fail (str): override fail message
            elem (str): element arg (if required)
            use_edit (bool): use edit flag to set value
        """
        _LOGGER.debug('CHECK PREF %s', func)
        _args = []
        if elem:
            _args = [elem]

        _kwargs = copy.copy(kwargs)
        _kwargs[flag] = True

        _cur_val = func(*_args, query=True, **_kwargs)

        self.write_log(
            f'check "{func.__name__}|{flag}" set to "{val}" '
            f'(current val "{_cur_val}"')
        _LOGGER.debug(' - CUR VAL "%s" (%s)', _cur_val, type(_cur_val).__name__)
        _LOGGER.debug(' - REQ VAL "%s" (%s)', val, type(val).__name__)
        _LOGGER.debug(' - MISMATCH %d', _cur_val != val)
        assert type(_cur_val) is type(val)

        if _cur_val != val:
            _fail = fail or (
                f'Setting "{func.__name__}|{flag}" is set to "{_cur_val}" '
                f'(should be "{val}")')
            _kwargs[flag] = val
            if use_edit:
                _kwargs['edit'] = True
            _fix = wrap_fn(func, *_args, **_kwargs)
            self.add_fail(_fail, fix=_fix)
            _LOGGER.debug(' - ADDED FAIL %s', _fail)

    def check_renderer(self):
        """Check whether the current renderer is implemented.

        Returns:
            (bool): whether check passed
        """
        _ren = cur_renderer()
        if _ren in ('mayaSoftware', ):
            self.add_fail(f'Renderer {_ren} not implemented')
            return False
        return True

    def check_shp(self, node):
        """Check node shapes.

        Checks for multiple shape nodes and shape nodes not matching
        transform.

        Args:
            node (CTransform): node to check

        Returns:
            (bool): whether check passed
        """
        _LOGGER.debug('CHECK SHP %s', node)
        _node = node
        if isinstance(_node, str):
            _node = pom.cast_node(_node)
        if not isinstance(_node, (
                pom.CTransform, pom.CMesh, pom.CCamera)):
            raise TypeError(_node)

        # Apply multiple shape checks - NOT: this is on CMesh init so check
        # is not required for mesh nodes
        if not isinstance(_node, (pom.CMesh, pom.CCamera)):

            # Ignore group nodes
            _shps = to_shps(str(_node))
            if not _shps:
                return True

            # Handle multiple shapes
            if len(_shps) > 1:
                _shps_s = '/'.join(_shps)
                _msg = f'Node "{_node}" has multiple shapes ({_shps_s})'
                self.add_fail(_msg, node=_node)
                return False

            raise NotImplementedError

        # Avoid checking shapes multiple times
        assert _node.shp
        if _node.shp in self._checked_shps:
            _LOGGER.debug(' - SHP ALREADY CHECKED')
            return True
        self._checked_shps.add(_node.shp)

        # Check shape name
        _cur_shp = _node.shp.to_clean()
        _LOGGER.debug(' - CUR SHP %s', _cur_shp)
        _correct_shp = f'{_node.to_clean()}Shape'
        _LOGGER.debug(' - COR SHP %s', _correct_shp)
        if not _cur_shp.startswith(_correct_shp):

            _LOGGER.debug(' - SHP NODE %s', _node.shp)

            # Ignore instanced shapes
            if _node.shp.is_instanced():
                self.write_log(' - ignoring instanced shape %s', _cur_shp)
                return True

            # Add fail
            if _node.shp.is_referenced():
                _desc = 'Referenced node'
                _fix = None
            else:
                _desc = 'Node'
                _fix = wrap_fn(_fix_bad_shape, _node.shp, _correct_shp)
            _msg = (
                f'{_desc} "{_node}" has badly named shape node "{_node.shp}" '
                f'(should be "{_correct_shp}")')
            _LOGGER.debug(' - ADDING FAIL %s', _msg)
            self.add_fail(_msg, fix=_fix, node=_node)
            return False

        return True

    def __repr__(self):
        _type = type(self).__name__.strip('_')
        return f'<SCMayaCheck:{_type}>'


def _fix_bad_shape(cur_shp, new_shp):
    """Fix a badly named shape.

    Args:
        cur_shp (str): current shape
        new_shp (str): correctly named shape
    """

    # Rename shapes in junk
    while True:
        check_heart()
        _candidates = sorted([
            _node for _node in cmds.ls(new_shp)
            if m_pipe.node_is_junk(_node) and
            _node != cur_shp])
        if not _candidates:
            break
        _LOGGER.debug(' - CANDIDATES %s', _candidates)
        _to_rename = _candidates.pop(0)
        _LOGGER.debug('   - TO RENAME %s', _to_rename)
        _new_name = to_unique(new_shp, ignore=[new_shp])
        _LOGGER.debug('   - NEW NAME %s', _new_name)
        cmds.rename(_to_rename, _new_name)

    # Rename intermediate node
    if cmds.objExists(new_shp):
        _node = pom.CNode(new_shp)
        if _node.plug['intermediateObject'].get_val():
            _new_name = to_unique(new_shp, ignore=[new_shp])
            _LOGGER.debug('   - NEW NAME %s', _new_name)
            _node.rename(_new_name)

    # Handle trg already exists as legit node
    _new_shp = new_shp
    if cmds.objExists(new_shp):
        _new_shp = to_unique(new_shp)

    cmds.rename(cur_shp, _new_shp)
