"""Tools for managing skeletons."""

# pylint: disable=not-an-iterable

import logging
import operator
import re
import time

from maya import cmds

from pini import dcc, qt
from pini.utils import (
    single, cache_property, basic_repr, passes_filter, cache_result, EMPTY,
    PROPERTIES, safe_zip, apply_filter, apply_deprecation, File)

from maya_pini.utils import (
    to_clean, bake_results, to_namespace, to_node, CONSTRAINT_TYPES)

from . import pom_joint

_LOGGER = logging.getLogger(__name__)
_NAME_MAPPINGS_YML = None
_HIK_MAPPINGS_FMT = None
if PROPERTIES:
    _NAME_MAPPINGS_YML = PROPERTIES.to_file('maya/skeleton/names.yml')
    _HIK_MAPPINGS_FMT = PROPERTIES.to_file('maya/skeleton/{name}_hik.yml').path


class CSkeleton:  # pylint: disable=too-many-public-methods
    """Represents a skeleton consisting of a number of joints."""

    def __init__(self, root):
        """Constructor.

        Args:
            root (CTransform): skeleton root joint
        """
        from maya_pini import open_maya as pom
        self.root = pom.CJoint(root)
        self.namespace = self.root.namespace

    @property
    def anim(self):
        """Find any animation applied to this skeleton.

        Returns:
            (CAnimCurve list): animation curve nodes
        """
        return list(filter(bool, [_plug.anim for _plug in self.plugs]))

    @property
    def hik_map(self):
        """Obtain HIK map for this skeleton.

        Returns:
            (dict): HIK map
        """
        return self._read_hik_map()

    @property
    def name(self):
        """Obtain name for this skeleton.

        This relies on $MAYA_PINI_SKELETON_NAMES yml file being set up. If a
        name hasn't been allocated, the user is asked to allocate one.

        Returns:
            (str): skeleton name
        """
        return self._read_name()

    @property
    def plugs(self):
        """Obtain list of animation plugs for this skeleton.

        This is the transform plugs on the root and the rotation plugs
        on all joints.

        Returns:
            (CPlug list): animation plugs
        """
        _plugs = [self.root.tx, self.root.ty, self.root.tz]
        for _jnt in self.joints:
            _plugs += [_jnt.rx, _jnt.ry, _jnt.rz]
        return tuple(_plugs)

    @property
    def ref(self):
        """Obtain this skeleton's reference.

        Returns:
            (CReference): parent reference
        """
        from maya_pini import open_maya as pom
        return pom.find_ref(self.namespace)

    @cache_property
    def joints(self):
        """Obtain list of joints in this skeleton.

        Returns:
            (CTransform list): joints (starting with root)
        """
        return tuple(self.find_joints())

    @property
    def uid_str(self):
        """Get unique identifier for this skeleton.

        This is all the joint names (without namespace) in path order,
        separated by commas for readability.

        Returns:
            (str): identifier
        """
        return ','.join([_jnt.clean_name for _jnt in self.joints])

    @property
    def _zero_pose_file(self):
        """Build path to zero pose file for this skeleton.

        NOTE: requires $PINI_PROPERTIES_PATH to be set.

        Returns:
            (File|None): zero pose file
        """
        if not PROPERTIES:
            return None
        return PROPERTIES.to_file(f'maya/skeleton/zero/{self.name}.pkl')

    def add_to_grp(self, grp):
        """Add root joint to the given group.

        Args:
            grp (str): group to add root to
        """
        return self.root.add_to_grp(grp)

    def bake(self, range_=None, simulation=True, add_offs=None):
        """Bake animation onto this skeleton.

        Args:
            range_ (tuple): override start/end frames
            simulation (bool): bake as simulation (slow but normally required)
            add_offs (CNode): node to add anim offset/mult chans to
        """
        _LOGGER.debug('BAKE RESULTS')
        _rng = range_ or dcc.t_range()
        _LOGGER.debug(' - RNG %s', _rng)
        _start = time.time()
        _LOGGER.debug(' - PLUGS %s', self.plugs)
        bake_results(self.plugs, range_=_rng, euler_filter=True,
                     simulation=simulation, add_offs=add_offs)
        _LOGGER.debug(' - BAKED RESULTS IN %.01fs', time.time() - _start)

    def bind_to(
            self, skel, mode='constrain', translate=True, filter_=None,
            catch=False):
        """This skeleton to another one.

        ie. this skeleton will be driven by the skeleton provided.

        Args:
            skel (CSkeleton): driver skeleton
            mode (str): how to connect joints
                constrain - use constraints
                connect - use direct connections
            translate (bool): connect translation on root
            filter_ (str): filter the list of joints to bind
            catch (bool): no error if bone fails to bind
        """
        from maya_pini import open_maya as pom
        _LOGGER.debug('BIND %s -> %s', self, skel)

        # Find connections to make
        _to_connect = []
        for _tgl, _trg_jnts, _cons_fn, _attr in [
                (translate, [self.root], pom.CMDS.pointConstraint, 't'),
                (True, self.joints, pom.CMDS.orientConstraint, 'r'),
        ]:
            if not _tgl:
                continue
            for _trg_jnt in _trg_jnts:
                _LOGGER.debug(' - BINDING %s', _trg_jnt)
                if filter_ and not passes_filter(_trg_jnt.clean_name, filter_):
                    continue
                _src_jnt = skel.to_joint(_trg_jnt)
                _LOGGER.debug('   - TARGET %s', _src_jnt)
                if not _src_jnt:
                    raise RuntimeError(
                        f'Target skeleton {skel} is missing joint '
                        f'{_trg_jnt.clean_name}')
                _to_connect.append((_src_jnt, _trg_jnt, _cons_fn, _attr))

        # Build connections
        _cnts = []
        for _src_jnt, _trg_jnt, _cons_fn, _attr in _to_connect:
            if mode == 'constrain':
                try:
                    _cnt = _cons_fn(_src_jnt, _trg_jnt, maintainOffset=True)
                except RuntimeError as _exc:
                    if catch:
                        continue
                    raise _exc
                _cnts.append(_cnt)
            elif mode == 'connect':
                for _axis in 'xyz':
                    _chan = _attr + _axis
                    _src_jnt.plug[_chan].connect(_trg_jnt.plug[_chan])
            else:
                raise ValueError(mode)

        return _cnts

    def build_blend(
            self, srcs, blend=None, allow_missing=False,
            interpolation='No Flip'):
        """Setup a blend between the provided sources.

        Args:
            srcs (CSkeleton list): sources to blend between
            blend (CPlug): blend plug to use (if none is passed then one is
                created on top node of this skeleton's reference)
            allow_missing (bool): no error if missing joints
            interpolation (str): interpolation for orient constraint

        Returns:
            (CPlug): blend plug
        """
        from maya_pini import open_maya as pom
        _LOGGER.debug('BUILD BLEND %s -> %s', srcs, blend)
        assert len(srcs) > 1

        # Get blend + blend inverse
        _blend = blend
        if not _blend:
            _ref = self.to_ref()
            _blend = _ref.top_node.add_attr(
                'blend', 0.0, min_val=0, max_val=len(srcs) - 1)
        _tfm = _blend.node

        # Build blend weight attrs
        _blend_ws = []
        for _idx in range(len(srcs)):
            _blend_w = _tfm.add_attr(
                f'blend_w{_idx}', 0.0, min_val=0, max_val=1)
            for _driver_val, _val in [
                    (_idx - 1, 0),
                    (_idx, 1),
                    (_idx + 1, 0),
            ]:
                cmds.setDrivenKeyframe(
                    _blend_w, currentDriver=_blend, value=_val,
                    driverValue=_driver_val, inTangentType='linear',
                    outTangentType='linear')
            _blend_ws.append(_blend_w)

        # Build constraints
        for _b_jnts, _cons_fn in [
                ([self.root], pom.CMDS.pointConstraint),
                (self.joints, pom.CMDS.orientConstraint),
        ]:
            for _b_jnt in _b_jnts:

                # Build constraint
                _src_jnts = list(filter(bool, [
                    _src.to_joint(_b_jnt) for _src in srcs]))
                if allow_missing and not _src_jnts:
                    continue
                assert _src_jnts
                _args = _src_jnts + [_b_jnt]
                _LOGGER.debug(
                    ' - BUILD CONSTRAINT %s %s -> %s (%d)', _cons_fn,
                    _src_jnts, _b_jnt, _cons_fn is pom.CMDS.orientConstraint)
                _cons = _cons_fn(*_args, maintainOffset=False)
                _type = _cons.object_type()
                _LOGGER.debug(' - TYPE %s', _type)
                if _type == 'orientConstraint':
                    _cons.plug['interpType'].set_enum(interpolation)

                # Connect weights
                for _idx, _blend_w in enumerate(_blend_ws):
                    _blend_w.connect(_cons.plug[f'w{_idx:d}'])

        self.set_col('red')

        return _blend

    def build_hik(self, **kwargs):
        """Build HIK on this skeleton.

        Returns:
            (PHIKNode): HIK system
        """
        from maya_pini import hik
        return hik.build_hik(self, **kwargs)

    def duplicate(self, delete_constraints=False):
        """Duplicate this skeleton.

        Args:
            delete_constraints (bool): delete any leftover constraints
                in the skeleton

        Returns:
            (CSkeleton): duplicate skeleton
        """
        _LOGGER.debug('DUPLICATE %s root=%s', self, self.root)
        _dup = self.root.duplicate()
        _LOGGER.debug(' - DUP NODE %s', _dup)
        if delete_constraints:
            _ctns = _dup.find_children(types=CONSTRAINT_TYPES, recursive=True)
            if _ctns:
                cmds.delete(_ctns)
        return CSkeleton(_dup)

    def find_hik(self):
        """Find HIK system associated with this skeleton.

        Returns:
            (PHIKNode): HIK system
        """
        from maya_pini import hik
        _char_p = self.root.plug['Character']
        _hiks = sorted(set(_char_p.find_connections(plugs=False)))
        if len(_hiks) > 1:
            raise RuntimeError(_hiks)
        _node = single(_hiks)
        return hik.PHIKNode(_node)

    def find_joint(self, name, side=None, catch=True):
        """Find a joint in this skeleton.

        Args:
            name (str): match by joint name
            side (str): filter by joint side (L/R)
            catch (bool): no error of no joint found

        Returns:
            (CJoint): matching joint
        """
        _LOGGER.debug('FIND JOINT %s side=%s %s', name, side, self)
        _jnts = self.joints
        _LOGGER.debug(' - JNTS %s', _jnts)

        # Apply side filter
        _side = {
            'left': 'L',
            'right': 'R'
        }.get(side.lower() if side else None, side)
        if _side in ('L', 'R', 'C'):
            _jnts = [_jnt for _jnt in _jnts if _jnt.side == _side]
        elif side is None:
            pass
        else:
            raise ValueError(_side)
        _LOGGER.debug(' - SIDE FILTERED %s %s', _side, _jnts)

        # Try match suffix
        _suffix_jnt = single([
            _jnt for _jnt in _jnts if str(_jnt).endswith(name)], catch=True)
        if _suffix_jnt:
            return _suffix_jnt
        _LOGGER.debug(' - SUFFIX FAILED')

        # Try match by side-split
        _ss_jnts = [
            (_jnt, re.split('left|right', str(_jnt).lower())[-1])
            for _jnt in _jnts]
        _LOGGER.debug(' - SS JOINTS %s', _ss_jnts)
        _ss_jnt = single([
            _jnt for _jnt, _ss in _ss_jnts if _ss == name.lower()], catch=True)
        if _ss_jnt:
            return _ss_jnt

        _LOGGER.debug(' - FAILED %s', _jnts)
        if catch:
            return None
        raise ValueError(name)

    def find_joints(self, filter_=None):
        """Find joints in this skeleton.

        Args:
            filter_ (str): apply joint name filter

        Returns:
            (CJoint list): joints
        """
        _jnts = [self.root] + self.root.cmds.listRelatives(
            allDescendents=True, type='joint')
        _jnts.sort(key=operator.methodcaller('to_long'))
        assert _jnts[0] == self.root
        if filter_:
            _jnts = apply_filter(_jnts, filter_, key=to_clean)
        return _jnts

    def hide(self):
        """Hide this skeleton via its root."""
        self.root.hide()

    def loop(self):
        """Loop this skeleton's animation."""
        for _plug in self.plugs:
            _offset = _plug.attr in ['tz']
            if not _plug.anim:
                continue
            _plug.anim.loop(offset=_offset)

    def matches(self, skel, dp=4, catch=False):
        """Test whether this skeleton matches the pose of another one.

        Args:
            skel (CSkeleton): skeleton to compare with
            dp (int): match decimal places
            catch (bool): no error if skeletons fail to match

        Returns:
            (bool): whether skeletons match
        """
        _LOGGER.debug('MATCHES %s -> %s', self, skel)
        for _this_jnt, _other_jnt in safe_zip(self.joints, skel.joints):
            for _axis in 'xyz':
                _this_plug = _this_jnt.plug[f'r{_axis}']
                _this_val = round(_this_plug.get_val(), dp)
                _other_plug = _other_jnt.plug[f'r{_axis}']
                _other_val = round(_other_plug.get_val(), dp)
                _LOGGER.debug(
                    ' - CMP %s=%s %s=%s', _this_plug, _this_val,
                    _other_plug, _other_val)
                if _this_val != _other_val:
                    _LOGGER.info('MATCH FAIL')
                    _LOGGER.info(' - THIS %s %s', _this_plug, _this_val)
                    _LOGGER.info(' - OTHER %s %s', _other_plug, _other_val)
                    if catch:
                        return False
                    raise RuntimeError(f'Attr mismatch {_this_jnt}')
        return True

    def parent(self, *args, **kwargs):
        """Apply parenting of this skeleton's root."""
        self.root.parent(*args, **kwargs)

    @cache_result
    def _read_hik_map(self, force=False):
        """Read HIK map from file.

        Args:
            force (bool): force reread from disk

        Returns:
            (dict): HIK map
        """
        _yml = File(_HIK_MAPPINGS_FMT.format(name=self.name))
        if not _yml.exists():
            return None
        return _yml.read_yml()

    def _read_name(self):
        """Read name of this skeleton.

        This relies on $MAYA_PINI_SKELETON_NAMES being set up.

        Returns:
            (str): skeleton name
        """
        _mappings = _read_name_mappings()
        if self.uid_str not in _mappings:
            _LOGGER.info(' - NAMES %s', sorted(set(_mappings.values())))
            _name = qt.input_dialog(
                'Enter name for this skeleton:',
                title='Skeleton Naming')
            assert _name not in _mappings.values()
            _mappings[self.uid_str] = _name
            _NAME_MAPPINGS_YML.write_yml(_mappings)
            _mappings = _read_name_mappings(force=True)
            assert self.uid_str in _mappings
        return _mappings[self.uid_str]

    @cache_result
    def _read_zero_pose(self, force=False):
        """Read zero pose from file.

        Args:
            force (bool): force rebuild cache

        Returns:
            (dict|None): zero pose (if one has been saved)
        """
        if self._zero_pose_file and self._zero_pose_file.exists():
            return self._zero_pose_file.read_pkl()
        return None

    def set_col(self, col, mode='viewport'):
        """Set colour of this skeleton.

        Args:
            col (str): colour to apply (eg. red/green/blue)
            mode (str): what to apply
                viewport - update viewport colour (default)
                outliner - update outliner colour
                all - update both
        """
        for _jnt in self.joints:
            _jnt.set_col(col, mode=mode)

    def set_hik_map(self, map_=None):
        """Set HIK map for this skeleton.

        Args:
            map_ (dict): map to apply
        """
        _LOGGER.info('SET HIK MAP')

        # Obtain map
        _map = map_
        if not _map:
            _hik = self.find_hik()
            assert _hik
            _map = _hik.read_map(result='clean')

        # Check map is correct format
        assert isinstance(_map, dict)
        for _hik_jnt, _jnt_name in _map.items():
            assert isinstance(_hik_jnt, str)
            assert isinstance(_jnt_name, str)
            _jnt = to_node(_jnt_name, namespace=self.namespace)
            _LOGGER.info(
                '   - CHECK JNT %s %s -> %s', _hik_jnt, _jnt_name, _jnt)
            assert cmds.objExists(_jnt)
            assert _jnt in self.joints

        # Write to file
        _file = File(_HIK_MAPPINGS_FMT.format(name=self.name))
        _LOGGER.info(' - FILE %s', _file)
        _file.write_yml(_map)
        self._read_hik_map(force=True)  # Update cache

    def set_joint_radius(self, radius):
        """Set radius for all joints.

        Args:
            radius (float): radius to apply
        """
        for _jnt in self.joints:
            _jnt.plug['radius'].set_val(radius)

    def set_pose(self, pose, break_conns=False):
        """Apply a pose to this skeleton.

        Args:
            pose (dict): joint position data
            break_conns (bool): break connections on apply
        """
        _LOGGER.debug('SET POSE')
        for _plug_s, _val in pose.items():
            _node, _attr = _plug_s.split('.')
            _jnt_name = f'{self.namespace}:{_node}' if self.namespace else _node
            _jnt = pom_joint.CJoint(_jnt_name)
            _plug = _jnt.plug[_attr]
            _LOGGER.debug(' - APPLY %s -> %s', _plug, _val)
            _plug.set_val(_val, break_conns=break_conns)

    def set_zero_pose(self, pose=None):
        """Set zero pose for this skeleton.

        This is saved to file and applied whenever this skeleton is zeroed,
        allowed skeletons with offsets on their zero poses to be correctly
        reset.

        Args:
            pose (dict): pose to apply
        """
        _pose = pose or self.to_pose()
        self._zero_pose_file.write_pkl(_pose)
        self._read_zero_pose(force=True)

    def t_dur(self):
        """Obtain this skeleton's animation's timeline duration.

        Returns:
            (float): duration (in frames)
        """
        return self.root.tx.t_dur()

    def t_offset(self, offset):
        """Apply a time offset to this skeleton's animation curves.

        Args:
            offset (float): offset to apply (in frames)
        """
        for _plug in self.plugs:
            _plug.t_offset(offset)

    def t_range(self, class_=float):
        """Determine animation range.

        Args:
            class_ (class): override class of result

        Returns:
            (tuple): start/end frames
        """
        return self.root.tx.t_range(class_=class_)

    def to_bbox(self):
        """Obtain bounding box for this skeleton.

        Returns:
            (CBoundingBox): bbox
        """
        from maya_pini import open_maya as pom
        return pom.to_bbox(self.joints)

    def to_joint(self, name, catch=True, log=9):
        """Find a joint in this skeleton.

        Args:
            name (str): match by name
            catch (bool): no error if no joint found
            log (int): apply log level

        Returns:
            (CJoint): joint
        """
        from maya_pini import open_maya as pom
        _LOGGER.log(log, 'TO JOINT %s', name)

        # Try simple name match
        _name = to_clean(name)
        _node = to_node(_name, namespace=self.namespace)
        _LOGGER.log(log, ' - NODE %s', _node)
        if cmds.objExists(_node):
            return pom.CJoint(_node)
        _LOGGER.log(log, ' - NODE DOES NOT EXIST')

        if not catch:
            raise ValueError(name)
        return None

    def to_name(self, catch=True):
        """Obtain name assigned to this skeleton.

        Args:
            catch (bool): no error if no name assigned

        Returns:
            (str): skeleton name
        """
        try:
            return self._read_name()
        except RuntimeError as _exc:
            if catch:
                return None
            raise _exc

    def to_pose(self):
        """Read this skeleton's current pose.

        Returns:
            (dict): joint position data
        """
        _pose = {}
        for _plug in self.plugs:
            _key = f'{_plug.node.clean_name}.{_plug.attr}'
            _pose[_key] = round(_plug.get_val(), 3)
        return _pose

    def to_ref(self):
        """Find this skeleton's associated reference.

        Returns:
            (FileRef): reference
        """
        from maya_pini import open_maya as pom
        return pom.find_ref(self.namespace)

    def unhide(self):
        """Show this skelton via its root joint."""
        self.root.unhide()

    def zero(self, break_conns=False, filter_=None):
        """Zero out this skeleton.

        Args:
            break_conns (bool): break connections
            filter_ (str): apply name filter for joints to zero
        """
        _LOGGER.debug('ZERO %s', self)

        # Check for saved pose
        _zero_pose = self._read_zero_pose()
        if _zero_pose:
            _LOGGER.info(' - APPLYING SAVED ZERO POSE')
            self.set_pose(_zero_pose, break_conns=break_conns)
            return

        # Otherwise simply zero joints
        for _jnt in self.find_joints(filter_=filter_):
            for _plug in [_jnt.rx, _jnt.ry, _jnt.rz]:
                if _plug.is_locked():
                    continue
                _plug.set_val(0)
                if break_conns:
                    _plug.break_conns()

    def __repr__(self):
        return basic_repr(self, str(self.root), separator='|')


def find_skel(match=None, selected=False, catch=False, **kwargs):  # pylint: disable=too-many-return-statements
    """Find a skeleton in the current scene.

    Args:
        match (str): match by filter or namespace
        selected (bool): match only selected skeletons
        catch (bool): no error if exactly one skeleton not found

    Returns:
        (CSkeleton): matching skeleton
    """
    _LOGGER.debug('FIND SKELETON')

    if selected:
        return CSkeleton(single(cmds.ls(selection=True)))

    _skels = find_skels(**kwargs)
    _LOGGER.debug(' - MATCHED %d SKELS %s', len(_skels), _skels)

    if not match and len(_skels) == 1:
        return single(_skels)

    _ns_matches = [_skel for _skel in _skels if _skel.namespace == match]
    if len(_ns_matches) == 1:
        return single(_ns_matches)

    _root_matches = [
        _skel for _skel in _skels
        if match in (_skel.root, _skel.root.to_clean())]
    _LOGGER.debug(' - FOUND %d ROOT MATCHES', len(_root_matches))
    if len(_root_matches) == 1:
        return single(_root_matches)

    # Try match as namespace filter
    _ns_filter_matches = [
        _skel for _skel in _skels
        if _skel.namespace and
        passes_filter(_skel.namespace, match)]
    if len(_ns_filter_matches) == 1:
        return single(_ns_filter_matches)

    # Try root namespace match
    _root_ns_matches = [
        _skel for _skel in _skels
        if _skel.namespace == match or
        (_skel.namespace and _skel.namespace.split(':')[0] == match)]
    if len(_root_ns_matches) == 1:
        return single(_root_ns_matches)

    if catch:
        return None
    raise ValueError(f'Failed to find skeleton {match or kwargs}')


def find_skeleton(*args, **kwargs):
    """Find a skeleton in the current scene (deprecated).

    Returns:
        (CSkeleton): matching skeleton
    """
    apply_deprecation('15/07/26', 'Use find_skel')
    return find_skel(*args, **kwargs)


def find_skels(
        namespace=EMPTY, filter_=None, referenced=None, min_jnts=None):
    """Find skeletons in the current scene.

    Args:
        namespace (str): filter by exact namespace
        filter_ (str): apply namespace filter
        referenced (bool): filter by referenced status
        min_jnts (int): ignore skeletons with less than this many joints

    Returns:
        (CSkeleton list): matching skeletons
    """
    _skels = []
    for _skel in _read_skels():
        if namespace is not EMPTY and _skel.namespace != namespace:
            continue
        if not passes_filter(_skel.namespace, filter_):
            continue
        if referenced is not None and _skel.root.is_referenced() != referenced:
            continue
        if min_jnts and len(_skel.joints) <= min_jnts:
            continue
        _skels.append(_skel)
    return _skels


def find_skeletons(*args, **kwargs):
    """Find skeletons in the current scene (deprecated).

    Returns:
        (CSkeleton list): matching skeletons
    """
    apply_deprecation('15/07/26', 'Use find_skels')
    return find_skels(*args, **kwargs)


def _read_skels():
    """Read skeletons in the current scene.

    Returns:
        (CSkeleton list): skeletons
    """
    from maya_pini import open_maya as pom

    _skels = []
    for _jnt in pom.CMDS.ls(exactType='joint'):
        _parent = _jnt.to_parent()
        if _parent and _parent.object_type() == 'joint':
            continue
        _skel = CSkeleton(_jnt)
        _skels.append(_skel)

    return _skels


@cache_result
def _read_name_mappings(force=False):
    """Read name mappings yml file.

    Args:
        force (bool): force reread from disk

    Returns:
        (dict): skeleton names
    """
    if not _NAME_MAPPINGS_YML:
        raise RuntimeError(
            'No name mapping found - $MAYA_PINI_SKELETON_NAMES not set')
    return _NAME_MAPPINGS_YML.read_yml(catch=True)


def sel_skel():
    """Read selected skeleton.

    Returns:
        (CSkeleton): selected skeleton
    """
    _nss = {to_namespace(_node)
            for _node in cmds.ls(selection=True) or []}
    _ns = single(_nss)
    return find_skel(namespace=_ns)


def selected_skeleton(*args, **kwargs):
    """Read selected skeleton (deprecated).

    Returns:
        (CSkeleton): selected skeleton
    """
    apply_deprecation('15/07/26', 'Use sel_skel')
    return sel_skel(*args, **kwargs)
