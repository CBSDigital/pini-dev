"""Tools for managing the base File object."""

import filecmp
import logging
import json
import os
import pickle
import platform
import shutil
import time

import yaml

from . import up_path, up_utils
from ..u_system import system

_LOGGER = logging.getLogger(__name__)
_DIFF_TOOL = None
_BKP_FMT = '.bkp/{base}_{tstr}_{user}'


class ReadDataError(RuntimeError):
    """Raised when a data archive (eg. pkl/yml) errors on read."""


def _find_diff_exe():
    """Find diff tool executable.

    Returns:
        (str): path to diff tool
    """
    global _DIFF_TOOL

    if _DIFF_TOOL:
        return _DIFF_TOOL

    from pini.utils import find_exe
    for _name in ['Diffinity', 'meld']:
        _exe = find_exe(_name)
        if _exe:
            _DIFF_TOOL = _exe
            return _exe

    raise RuntimeError('No diff tool found')


class File(up_path.Path):  # pylint: disable=too-many-public-methods
    """Represents a file on disk."""

    def apply_extn(self, extn):
        """Swap out the extension of this file.

        Args:
            extn (str): extension to apply

        Returns:
            (File): updated file
        """
        _path = f'{self.dir}/{self.base}.{extn}'
        return File(_path)

    def bkp(self, force=True, verbose=1):
        """Backup this file.

        Args:
            force (bool): overwrite existing without confirmation
            verbose (int): print process data

        Returns:
            (File): bkp file
        """
        _start = time.time()
        if not self.exists():
            _LOGGER.warning('UNABLE TO BACKUP MISSING FILE %s', self.path)
            return None

        # Check for unchanged
        _bkps = self.find_bkps()
        _LOGGER.debug(' - FOUND %d BKPS', len(_bkps))
        if _bkps:
            _latest = _bkps[-1]
            _LOGGER.debug(' - LATEST BKP %s', _latest)
            if self.matches(_latest):
                _LOGGER.warning('NO CHANGES SINCE LAST BKP %s', self.path)
                return _latest

        _bkp = self.to_bkp()
        self.copy_to(_bkp, force=force)
        if verbose:
            _LOGGER.info(
                'SAVED BKP %s (%.01fs)', _bkp.path, time.time() - _start)

        return _bkp

    def browser(self):
        """Open a browser in this file's parent directory."""
        self.to_dir().browser()

    def copy_to(self, trg, force=False, diff=False, catch=False, verbose=1):
        """Copy this file.

        Args:
            trg (str): target location
            force (bool): overwrite existing without warning dialog
            diff (bool): show diffs
            catch (bool): no error if fail to copy
            verbose (int): print process data (required)
        """
        up_utils.error_on_file_system_disabled()
        _LOGGER.debug('COPY TO %s', self)
        _LOGGER.debug(' - TARGET %s', trg)

        # Check for existing
        _trg = File(trg)
        if _trg.exists():
            _LOGGER.debug(' - TARGET EXISTS')
            if self.matches(_trg):
                if verbose:
                    _LOGGER.info('FILES MATCH')
                return
            if diff:
                self.diff(_trg)
                if self.matches(_trg):
                    _LOGGER.info('FILES MATCH')
                    return
            if not force:
                from pini import qt, icons
                _result = qt.yes_no_cancel(
                    f'Replace existing file:\n\n{_trg.path}\n\nwith this '
                    f'one?\n\n{self.path}',
                    icon=icons.find('Spider'))
                if not _result:
                    return

        # Apply copy
        _trg.test_dir()
        if platform.system() == 'Windows' and len(_trg.path) > 260:
            raise RuntimeError(
                f'Path is longer ({len(_trg.path)}) than windows path '
                f'limit (260) {_trg.path}')
        try:
            shutil.copyfile(self.path, _trg.path)
        except PermissionError as _exc:
            if catch:
                _LOGGER.error(_exc)
                return
            raise _exc

    def delete(
            self, wording='delete', execute=True, icon=None, force=False,
            verbose=True):
        """Delete this file.

        Args:
            wording (str): override wording of warning dialog
            execute (bool): execute the deletion (this can be disabled
                if deletion will occur later but the warning is useful)
            icon (str): path to icon for confirmation dialog
            force (bool): delete without warning dialog
            verbose (int): print out contents of confirmation dialog
        """
        up_utils.error_on_file_system_disabled()
        if not self.exists():
            return
        if not force:
            from pini import qt, icons
            _icon = icon or icons.find('Sponge')
            qt.ok_cancel(
                title=f'Confirm {wording}',
                icon=_icon,
                msg=f'{wording.capitalize()} existing file?\n\n{self.path}',
                verbose=verbose)
        if execute:
            os.remove(self.path)

    def diff(self, other, modal=True, check_extn=True):
        """Show diffs between this and another file.

        Args:
            other (str): file to compare with
            modal (bool): launch diff tool modally (default is on)
            check_extn (bool): check file extension is approved
        """
        _other = File(other)

        # Safety checks (avoid comparing binary)
        assert self.exists()
        if not _other.exists():
            raise OSError('Missing file ' + _other.path)
        if self.matches(_other):
            raise RuntimeError("Files are identical")
        if check_extn and self.extn not in [
                'py', 'txt', None, 'yml', 'gizmo', 'mel', 'cs', 'env',
                'xml', 'bat', 'vbs', 'ma', 'md', 'ui', 'rc', 'html',
                'kdenlive', 'json', 'xgen']:
            raise ValueError(self.extn)

        # Execute diff
        _cmds = [_find_diff_exe(), self.path, _other.path]
        system(_cmds, result=modal)

    def edit(self, line_n=None, verbose=0):
        """Edit this file in text editor.

        Args:
            line_n (int): line number to open file at
            verbose (int): print process data
        """
        _subl = os.environ.get('SUBL_EXE')
        if _subl:
            assert File(_subl).exists()
        _subl = _subl or 'subl'
        _arg = self.path
        if line_n is not None:
            _arg += f':{line_n:d}'
        _LOGGER.debug('EXE %s', _subl)
        _cmds = [_subl, _arg]
        system(_cmds, verbose=verbose, result=False)

    def find_bkps(self):
        """Find backups of this file.

        Returns:
            (File list): backup files
        """
        _LOGGER.debug('FIND BKPS %s', self.path)

        # Read bkp format
        _head, _tail = _BKP_FMT.split('{tstr}')
        _head = _head.format(base=self.base)
        _LOGGER.debug(' - HEAD/TAIL %s', _head)
        _dir, _head = _head.rsplit('/', 1)
        _LOGGER.debug(' - DIR/BASE %s %s', _dir, _head)
        _dir = self.to_dir().to_subdir(_dir)
        _LOGGER.debug(' - DIR %s', _dir)

        _bkps = []
        for _file in _dir.find(
                head=_head, class_=True, type_='f', extn=self.extn,
                hidden=True, catch_missing=True, depth=1):
            _LOGGER.debug(' - FILE %s', _file)
            _tail = _file.base[len(_head):]
            _LOGGER.debug('   - TAIL %s', _tail)
            _tokens = _tail.split('_')
            if len(_tokens) != 3:
                continue
            _date, _time, _user = _tokens
            if not _date.isdigit() or not _time.isdigit():
                _LOGGER.debug('   - BAD DATE / TIME %s', _date, _time)
                continue
            _bkps.append(_file)
        _LOGGER.debug(' - FOUND %d BKPS', len(_bkps))
        return _bkps

    def find_and_replace_text(self, find, replace, force=False, diff=False):
        """Find and replace the body of this file.

        Args:
            find (str): string to find
            replace (str): string to replace
            force (bool): overwrite without confirmation
            diff (bool): show diffs
        """
        _body = self.read().replace(find, replace)
        if diff:
            _tmp = self.to_file(dir_=up_utils.TMP_PATH)
            _tmp.write(_body, force=True)
            _tmp.diff(self)
            if self.read() == _body:
                return
        self.write(_body, force=force, wording='Update')

    def flush_bkps(self, count=10, force=False):
        """Flush old backup files.

        Args:
            count (int): how many backups to leave.
            force (bool): remove old backups without confirmation
        """
        from pini import qt
        _bkps = self.find_bkps()
        _to_flush = _bkps[:-count]
        if not _to_flush:
            _LOGGER.info('NO BKPS TO FLUSH')
            return
        if not force:
            qt.ok_cancel(
                'Remove {:d} old backup files?\n\n{}'.format(
                    len(_to_flush), '\n'.join(_bkp.path for _bkp in _to_flush)))
        for _bkp in _to_flush:
            _bkp.delete(force=True)

    def is_editable(self):
        """Test whether this file can be opened in a text editor.

        Returns:
            (bool): editable
        """
        return self.extn in ['py', 'ma', 'nk', 'txt', 'atom']

    def matches(self, other, ignore_eol=False):
        """Test if this file matches another one.

        Args:
            other (str): path to other file
            ignore_eol (bool): ignore line endings (will error on binary)

        Returns:
            (bool): whether files match
        """
        up_utils.error_on_file_system_disabled()
        _other = File(other)
        if ignore_eol:
            return self.read() == _other.read()
        return filecmp.cmp(self.path, _other.path)

    def move_to(self, target, force=False):
        """Move this file to another location.

        Args:
            target (str): target location
            force (bool): overwrite existing target without confirmation
        """
        up_utils.error_on_file_system_disabled()
        _trg = File(target)
        _trg.delete(force=force, wording='replace')
        _trg.test_dir()
        shutil.move(self.path, _trg.path)

    def read(self, encoding='utf-8', errors=None, catch=False):
        """Read contents of this file as text.

        Args:
            encoding (str): override default encoding (utf-8)
            errors (str): how to handle enoding errors
                None/strict - raise as error
                replace - swap each bad char for the replacement char
                ignore - ignore bad chars
            catch (bool): no error if file missing

        Returns:
            (str): file contents
        """
        up_utils.error_on_file_system_disabled()

        if not self.exists():
            if catch:
                return None
            raise OSError('File does not exist ' + self.path)

        with open(self.path, 'r', encoding=encoding, errors=errors) as _hook:
            _body = _hook.read()

        return _body

    def read_json(self):
        """Read this file as json.

        Returns:
            (dict): json data
        """
        _body = self.read()
        return json.loads(_body)

    def read_lines(self, encoding='utf-8', body=None):
        """Read lines of this file.

        Args:
            encoding (str): override default encoding (utf-8)
            body (str): override body (can be use to limit unnecessary reads)

        Returns:
            (str list): text lines
        """
        _body = body or self.read(encoding=encoding)
        return _body.split('\n')

    def read_pkl(self, catch=False):
        """Read pickle file.

        Args:
            catch (bool): no error if fail to read (return empty dict)

        Returns:
            (any): pickled data
        """
        if not self.exists():
            if catch:
                return {}
            raise OSError('Missing file ' + self.path)

        try:
            with open(self.path, "rb") as _handle:
                _obj = pickle.load(_handle)
        except Exception as _exc:
            if catch:
                return {}
            _handle.close()
            raise ReadDataError(f'{_exc} {self.path}') from _exc
        _handle.close()
        return _obj

    def _read_size(self, catch=True):
        """Read size of this file.

        Args:
            catch (bool): no error on permissions fail

        Returns:
            (int): size in bytes
        """
        try:
            return os.path.getsize(self.path)
        except OSError as _exc:
            if catch:
                return 0
            raise _exc

    def read_yml(self, encoding=None, catch=False):
        """Read this file as yaml.

        Args:
            encoding (str): force encoding (eg. utf-8)
            catch (bool): no error on file missing or yaml parse fail

        Returns:
            (any): file contents
        """
        _LOGGER.debug('READ YAML: %s', yaml)

        # Read contents
        if not self.exists(catch=catch):
            if catch:
                return {}
            raise OSError('Missing file ' + self.path)
        try:
            _body = self.read(encoding=encoding)
        except IOError as _exc:
            if catch:
                return {}
            raise _exc
        assert isinstance(_body, str)

        # Parse contents
        try:
            return yaml.unsafe_load(_body)
        except Exception as _exc:
            _LOGGER.info('SCANNER ERROR: %s', _exc)
            _LOGGER.info(' - FILE: %s', self.path)
            _LOGGER.info(' - MESSAGE %s', str(_exc))
            if catch:
                return {}
            raise RuntimeError('Yaml scanner error ' + self.path) from _exc

    def to_bkp(self):
        """Obtain backup file for this file.

        Backups are stored in a hidden folder with a date and user
        stamp appended to the filename.

        Returns:
            (File): backup file
        """
        from pini.utils import get_user
        _base = _BKP_FMT.format(
            base=self.base,
            tstr=time.strftime('%y%m%d_%H%M%S'),
            user=get_user())
        return self.to_file(base=_base, extn=self.extn)

    def to_file(
            self, filename=None, dir_=None, base=None, extn=None,
            hidden=False, class_=None):
        """Build a file object with matching attributes to this one.

        Args:
            filename (str): update filename
            dir_ (str): update directory
            base (str): update filename base
            extn (str): update extension
            hidden (bool): make file hidden (add . prefix to filename)
            class_ (class): override file class

        Returns:
            (File): updated file object
        """
        _LOGGER.debug('TO FILE')
        from pini.utils import Dir
        _class = class_ or File
        if filename:
            assert not base and not extn
            _filename = filename
        else:
            assert not filename
            _extn = extn or self.extn
            _LOGGER.debug(' - EXTN %s %s', extn, _extn)
            _base = base or self.base
            if not _extn:
                _filename = _base
            else:
                _filename = f'{_base}.{_extn}'
        if hidden:
            _filename = '.' + _filename
        _LOGGER.debug(' - FILENAME %s', _filename)
        _path = f'{Dir(dir_ or self.dir).path}/{_filename}'
        _LOGGER.debug(' - PATH %s', _path)
        return _class(_path)

    def touch(self):
        """Touch this file.

        Create an empty file if it doesn't exist, otherwise just update
        the mtime.
        """
        up_utils.error_on_file_system_disabled()
        self.test_dir()
        self._pathlib.touch()

    def write(
            self, text, force=False, wording='Overwrite', encoding='utf-8',
            diff=False, newline=None):
        """Write text to this file.

        Args:
            text (str): text to write
            force (bool): replace existing contents without warning
            wording (str): override warning dialog wording
            encoding (str): apply encoding (eg. utf-8)
            diff (bool): offer to show diffs before overwrite
            newline (str): apply new line character
        """
        up_utils.error_on_file_system_disabled()

        # Handle replace
        if self.exists():
            if force:
                pass
            elif diff:
                self._write_apply_diff(text, wording)
                return
            else:
                from pini import qt
                qt.ok_cancel(f'{wording} existing file?\n\n{self.path}')
            os.remove(self.path)

        # Write file
        self.test_dir()
        _kwargs = {}
        if newline:
            _kwargs['newline'] = newline
        with open(self.path, 'w', encoding=encoding, **_kwargs) as _file:
            _file.write(text)

    def _write_apply_diff(self, text, wording=None):
        """Apply write with diff option.

        Args:
            text (str): text to write
            wording (str): wording for diffs dialog
        """
        from pini import qt
        from pini.utils import TMP

        # Apply show diffs
        _force = False
        _prompt = wording or 'Update file'
        _result = qt.raise_dialog(
            f'{_prompt}?\n\n{self.path}', title='Confirm',
            buttons=('Yes', 'Show diffs', 'No'))
        if _result == 'Yes':
            _force = True
        elif _result == 'No':
            return
        elif _result == 'Show diffs':
            _tmp = TMP.to_file(f'.pini/{self.filename}')
            _tmp.write(text, force=True)
            _tmp.diff(self)

        # Apply updates
        if self.read() == text:
            _LOGGER.info('UPDATES APPLIED IN DIFF TOOL')
            return
        if not _force:
            _result = qt.yes_no_cancel(
                f'Update file?\n\n{self.path}', title='Confirm')
        self.write(text, force=True)

    def write_json(self, data):
        """Write the given data as json.

        Args:
            data (dict): data to write
        """
        assert self.extn == 'json'
        self.write(json.dumps(data))

    def write_pkl(self, data, catch=False, force=False):
        """Write data to pickle file.

        Args:
            data (any): data to pickle
            catch (bool): no error if fail to write
            force (bool): replace existing file without confirmation
        """
        up_utils.error_on_file_system_disabled()
        self.test_dir()
        assert self.extn == 'pkl'

        try:
            self.delete(force=force, wording='replace')
            with open(self.path, "wb") as _handle:
                pickle.dump(data, _handle, protocol=0)
        except OSError as _exc:
            if catch:
                return
            raise _exc

    def write_yml(
            self, data, force=False, mode='w', fix_unicode=False,
            wording='replace'):
        """Write yaml data to this file.

        Args:
            data (any): data to write
            force (bool): replace existing contents without warning
            mode (str): write mode (default is w)
            fix_unicode (bool): save unicode as str - need to execute in
                safe mode which prevents arbitrary objects from being saved
            wording (str): override warning dialog wording
        """
        up_utils.error_on_file_system_disabled()
        assert self.extn == 'yml'
        if mode != 'a':
            self.delete(force=force, wording=wording)
        self.to_dir().mkdir()
        with open(self.path, mode=mode, encoding='utf-8') as _hook:
            if not fix_unicode:
                yaml.dump(data, _hook, default_flow_style=False)
            else:
                yaml.safe_dump(data, _hook, encoding='utf-8',
                               allow_unicode=True)
        _LOGGER.debug("WROTE YAML %s %s", self.nice_size(), self.path)
