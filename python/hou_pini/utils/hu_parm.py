"""Parameter utilities for houdini."""

import logging

import hou

from pini.utils import to_nice

_LOGGER = logging.getLogger(__name__)


def add_parm(node, name, value, label=None, help_=None, force=False):
    """Add parmeter to the given node.

    Args:
        node (Node): node to add parameter to
        name (str): parameter name
        value (any): parameter value
        label (str): parameter label
        help_ (str): help/tooltip for parameter
        force (bool): force apply value even if parm exists

    Returns:
        (Parm): parameter
    """
    _LOGGER.debug('ADD PARM %s %s %s', node, name, value)

    # Check existing parm
    _parm = node.parm(name)
    if _parm:
        _LOGGER.debug(' - PARM EXISTS %s', _parm)
        _type = _parm.parmTemplate().type().name()
        _LOGGER.debug(' - TYPE %s', _type)
        if _type == 'Float' and isinstance(value, float):
            pass
        else:
            raise NotImplementedError(f'Type check existing {_type}')

        if force:
            _parm.set(value)

        return _parm

    # Create parm
    _label = label or to_nice(name)
    _ptg = node.parmTemplateGroup()
    if isinstance(value, bool):
        _tmpl = hou.ToggleParmTemplate(
            name, _label, default_value=value, help=help_)
    elif isinstance(value, float):
        _tmpl = hou.FloatParmTemplate(
            name, label=_label, num_components=1, default_value=(value, ),
            help=help_)
    else:
        raise NotImplementedError(value)
    _ptg.append(_tmpl)
    node.setParmTemplateGroup(_ptg)
    _parm = node.parm(name)

    return _parm
