"""Tools for managing the check file object."""

import ast
import logging
import os
import re
import time

from pini import qt
from pini.utils import (
    File, PyFile, find_exe, system, get_method_to_file_cacher, MetadataFile,
    PyDef, PyClass, abs_path, to_str, cache_result, merge_dicts,
    passes_filter, to_time_f, nice_age, restore_cwd, HOME)

from . import r_docs, r_issue, r_autofix

DIR = File(__file__).to_dir()

_LOGGER = logging.getLogger(__name__)

_RELEASE_CFG = None
_PYLINT_RC = DIR.to_file('pylint.rc')


class CheckFile(MetadataFile):
    """Represents a file being released."""

    cache_loc = 'home'
    cache_namespace = 'release'

    def apply_checks(
            self, pylint=True, pycodestyle=True, force=False):
        """Apply release checks.

        Args:
            pylint (bool): apply pylint checks
            pycodestyle (bool): apply pycodestyle checks
            force (bool): force regenerate checks data
        """
        _LOGGER.debug('APPLY CHECKS %s', self)
        if self.has_passed_checks():
            return
        qt.close_all_progress_bars(
            filter_='PylintCheckFile PycodestyleCheckFile')

        # Run checks
        print()
        _LOGGER.info('CHECKING FILE %s', self)
        _LOGGER.info(' - FILENAME %s', self.filename)
        _LOGGER.info(' - CACHE FMT %s', self.cache_fmt)
        if self._is_empty():
            _LOGGER.info(' - IGNORING EMPTY FILE')
        else:
            _prog = qt.progress_dialog(
                'Checking file', stack_key='CheckFile')
            _LOGGER.debug(' - APPLYING CHECKS %s', self)
            self.apply_docs_check()
            _prog.set_pc(20)
            self.apply_autofix()
            _prog.set_pc(40)
            self.apply_simple_checks()
            _prog.set_pc(50)
            self.apply_deprecation_check()
            _prog.set_pc(60)
            if pylint:
                self.apply_pylint_check(force=force)
            _prog.set_pc(80)
            if pycodestyle:
                self.apply_pycodestyle_check(force=force)
            _prog.set_pc(100)
            _LOGGER.info(' - ALL CHECKS PASSED')

        # Mark as checked
        self.has_passed_checks(True, force=True)

    def _is_empty(self):
        """Test whether this file is empty.

        ie. whether it contains no meaningful code (comments are ignored).

        Returns:
            (bool): whether this is an empty file
        """
        _LOGGER.debug(' - IS EMPTY %s', self)
        assert self.extn in (None, 'py')
        _py = PyFile(self, check_extn=False)
        _ast = _py.to_ast()
        return not bool([
            _item for _item in _ast.body if not isinstance(_item, ast.Expr)])

    def apply_autofix(self, force=True):
        """Apply autofixes.

        Args:
            force (bool): apply updates without confirmation
        """
        r_autofix.apply_autofix(self, force=force)

    def apply_docs_check(self):
        """Apply docstrings checks."""
        _LOGGER.debug(' - APPLY DOCS CHECK %s', self)
        _is_test = '/tests/' in self.path
        if _is_test:
            return
        if self.filename == '__init__.py' and not self.read():
            return

        assert self.extn in ('py', None)
        _py = PyFile(self, check_extn=False)

        r_docs.check_mod_docs(_py)

        for _item in _py.find_children():
            if isinstance(_item, PyDef):
                r_docs.check_def_docs(_item)
            elif isinstance(_item, PyClass):
                r_docs.check_class_docs(_item)
                for _method in _item.find_defs():
                    r_docs.check_def_docs(_method)
            else:
                raise ValueError(_item)

    def apply_deprecation_check(self):
        """Check for deprecated code.

        Any deprecations older than half a year should be removed.
        """
        _LOGGER.debug('APPLY DEPRECATION CHECK %s', self)
        from pini.tools import error

        # Ignore this + definition + tests
        from pini.utils import u_deprecate
        for _file in [u_deprecate.__file__, __file__]:
            if abs_path(_file) == self.path:
                _LOGGER.debug(' - IGNORING FLAGGED FILE')
                return
        if self.is_test():
            _LOGGER.debug(' - IGNORING TEST')
            return

        _lines = self.read_lines()
        for _line_n, _line in enumerate(_lines, start=1):
            _stripped = _line.strip()
            if (
                    'apply_deprecation(' in _line and
                    not _stripped.startswith('#') and
                    not _stripped.startswith('def ')):
                _LOGGER.info('FOUND DEPRECATION %s', self)
                _line = _stripped
                _LOGGER.info(' - LINE %s', _line)
                assert _line.startswith('apply_deprecation(')
                if _line.endswith('apply_deprecation('):
                    _next_line = _lines[_line_n]
                    _LOGGER.debug(' - USING NEXT LINE %s', _next_line)
                    _tokens = re.split('["\']', _next_line)
                    _LOGGER.debug(' - TOKENS %s', _tokens)
                    _date_s = _tokens[1]
                else:
                    _date_s = re.split('["\']', _line)[1]
                _LOGGER.info(' - DATE S %s', _date_s)
                _age = time.time() - to_time_f(_date_s)
                _LOGGER.info(' - AGE %s', nice_age(_age))
                if _age > 60 * 60 * 24 * 7 * 25:
                    raise error.FileError(
                        'Out of date deprecation', file_=self, line_n=_line_n)

    def apply_pycodestyle_check(self, force=False):
        """Apply pycodestyle checks.

        Args:
            force (bool): force regenerate checks data
        """
        _reading = self.to_pycodestyle_reading(force=force)
        _issues = r_issue.to_pycodestyle_issues(_reading)
        _LOGGER.info('FOUND %d pycodestyle ISSUES', len(_issues))
        for _issue in qt.progress_bar(
                _issues, 'Checking {:d} pycodestyle issue{}',
                stack_key="PycodestyleCheckFile"):
            _LOGGER.info(' - ISSUE %s %s', _issue, _issue.desc)
            _LOGGER.info(' - FILE LINE=%d %s', _issue.line_n, self)
            raise _issue.to_error(self)
        _LOGGER.info(' - PYCODESTYLE SUCCESSFUL %s', self.path)

    def apply_pylint_check(self, force=False):
        """Apply pylint checks.

        Args:
            force (bool): force regenerate checks data
        """
        self._batch_apply_pylint_unused_imports()

        _issues = self.find_pylint_issues(force=force)
        _LOGGER.debug('FOUND %d pylint ISSUES', len(_issues))

        for _issue in qt.progress_bar(
                _issues, 'Checking {:d} pylint issue{}',
                stack_key="PylintCheckFile"):
            _LOGGER.info(' - ISSUE %s %s %s', _issue, _issue.name, _issue.desc)
            _LOGGER.info(' - FILE LINE=%d %s', _issue.line_n, self)
            _LOGGER.info(' - DISABLE # pylint: disable=%s', _issue.name)
            raise _issue.to_error(self)
        _LOGGER.debug(' - LINT SUCCESSFUL %s', self.path)

    def apply_simple_checks(self):
        """Apply simple checks."""
        from pini.tools import error

        _disable = _obt_cfg()['disable_checks']
        _too_long_filter = _disable.get('C0301', None)
        _check_line_len = (
            not self.is_test() and
            not passes_filter(self.path, _too_long_filter))
        _LOGGER.debug(
            ' - CHECK LINE LEN %d %s', _check_line_len, _too_long_filter)

        for _line_n, _line in enumerate(self.read_lines()):

            # Apply check line len
            if _check_line_len:
                _line = _line.split('  # pylint:', 1)[0]
                if len(_line) > 80:
                    raise error.FileError(
                        'Line too long', file_=self, line_n=_line_n + 1)

    @get_method_to_file_cacher(mtime_outdates=True)
    def has_passed_checks(self, val=False, force=False):
        """Check whether this file has already been checked.

        Args:
            val (bool): checked status to apply
            force (bool): force write status to disk

        Returns:
            (bool): whether file has been checked
        """
        return val

    def is_test(self):
        """Check whether this file is a unit/integration test.

        Returns:
            (bool): whether this is a test file
        """
        return '/tests/' in self.path

    def _batch_apply_pylint_unused_imports(self, write=True, force=False):
        """Batch apply pylint unused import issues.

        Args:
            write (bool): apply updates (disable for testings)
            force (bool): apply updates without confirmation

        Returns:
            (str): updated code
        """
        _LOGGER.debug('BATCH APPLY PYLINT UNUSED IMPORTS')
        _issues = self.find_pylint_issues(code='W0611')
        _cur = self.read()
        if len(_issues) < 2:
            _LOGGER.debug(' - NOT ENOUGH RESULTS')
            return _cur
        _fixed = r_issue.fix_unused_imports(file_=self, issues=_issues)
        if write and _fixed != _cur:
            self.write(
                _fixed, diff=True, wording='Batch apply unused imports?',
                force=force)
        return _fixed

    @get_method_to_file_cacher(mtime_outdates=True)
    def to_pycodestyle_reading(self, ignore=(), force=False):
        """Obtain pycodestyle reading for this file.

        Args:
            ignore (list): list of issues to ignore
            force (bool): force regenerate checks data

        Returns:
            (str): pycodestyle reading
        """
        _exe = _find_pycodestyle_exe()

        # Find checks to ignore
        _ignore = set(ignore) | {
            'E402',  # module level import not at top of file (use pylint)
            'E501',  # line too long
            'E722',  # bare except (use pylint)
            'W504',  # line break after binary operator'
            'E252',  # missing whitespace around parameter equals
        }
        for _key in ['disable_checks', 'disable_checks_pycodestyle']:
            for _check, _filter in _obt_cfg()[_key].items():
                if passes_filter(self.path, _filter):
                    _ignore.add(_check)
        _ignore = sorted(_ignore)
        _LOGGER.info(' - IGNORE %s', _ignore)
        _LOGGER.info(' - RELEASE CFG %s', _RELEASE_CFG)

        _cmds = [
            _exe,
            self,
            '--format', 'pylint',
        ]
        if _ignore:
            _cmds += ['--ignore', ','.join(_ignore), '--verbose']
        _result = system(_cmds, verbose=1)
        assert f'checking {self.path}' in _result
        return _result

    def find_pylint_issues(self, filter_=None, code=None, force=False):
        """Find pylint issues in this file.

        Args:
            filter_ (str): apply issue filter
            code (str): apply code filter
            force (bool): force reread issues from disk

        Returns:
            (PylintIssue list): matching issues
        """
        _reading = self.to_pylint_reading(force=force)
        _issues = []
        for _issue in r_issue.to_pylint_issues(_reading):
            if code and _issue.code != code:
                continue
            if filter_ and not passes_filter(_issue.filter_str, filter_):
                continue
            _issues.append(_issue)
        return _issues

    @restore_cwd
    @get_method_to_file_cacher(mtime_outdates=True)
    def to_pylint_reading(self, force=False):
        """Obtain pylint reading for this file.

        Args:
            force (bool): force regenerate checks data

        Returns:
            (str): pylint reading
        """
        from pini.tools import release

        # Find checks to disable
        _disable = set()
        if self.is_test():
            _disable |= {
                'C0301',  # line-too-long
                'C2801',  # unnecessary-dunder-call
                'C0302',  # too-many-lines
                'R0915',  # too-many-statements
                'W0212',  # protected-access
                'W0613',  # unused-argument
            }
        for _check, _filter in _obt_cfg()['disable_checks'].items():
            if passes_filter(self.path, _filter):
                _disable.add(_check)
        _disable = sorted(_disable)
        _LOGGER.info(' - DISABLE CHECKS %s', _disable)

        # Add dev code to init hook
        _py_dirs = []
        for _repo in release.REPOS:
            _py_dir = _repo.to_subdir('python')
            if _py_dir.exists():
                _py_dirs.append(_py_dir)
        _init = []
        if _py_dirs:
            _init += ['import sys']
            for _py_dir in _py_dirs:
                _init.append(f"sys.path.insert(0, '{_py_dir.path}')")

        # Build lint cmd
        _pylint = _find_pylint_exe()
        _cmds = [
            _pylint,
            self,
            '-f', 'parseable',
            '--extension-pkg-whitelist=PySide',
            '--rcfile', _PYLINT_RC,
        ]
        if _disable:
            _cmds += ['--disable', ','.join(_disable)]
        if _init:
            _init_py = '; '.join(_init)
            _cmds += ['--init-hook', _init_py]

        os.chdir(HOME.path)  # cwd affects import order
        _out, _err = system(_cmds, result='out/err', verbose=1)
        if 'Your code has been rated at' not in _out:
            _LOGGER.info('OUT')
            print(_out)
            _LOGGER.info('ERR')
            print(_err)
            raise RuntimeError(f'Linting failed {self.path}')
        return _out


def check_file(file_, pylint=True, pycodestyle=True):
    """Apply release checks to the given file.

    Args:
        file_ (str): path to file to check
        pylint (bool): apply pylint checks
        pycodestyle (bool): apply pycodestyle checks
    """
    _path = abs_path(to_str(file_))
    _file = CheckFile(_path)
    _file.apply_checks(pylint=pylint, pycodestyle=pycodestyle)


@cache_result
def _find_pycodestyle_exe():
    """Find pycodestyle exe.

    Returns:
        (File): exe
    """
    _exe = find_exe('pycodestyle')
    if _exe:
        return _exe

    import pycodestyle
    _exe = File(pycodestyle.__file__).to_dir(levels=2).to_file(
        'Scripts/pycodestyle.exe')
    if _exe.exists():
        return _exe

    raise ValueError


@cache_result
def _find_pylint_exe():
    """Find pylint exe.

    Returns:
        (File): exe
    """
    _exe = find_exe('pylint')
    if _exe:
        return _exe

    import pylint
    _exe = File(pylint.__file__).to_dir(levels=3).to_file(
        'Scripts/pylint.exe')
    if _exe.exists():
        return _exe

    raise ValueError


@cache_result
def _obt_cfg(force=False):
    """Obtain release config.

    Args:
        force (bool): force reread from disk

    Returns:
        (dict): release config
    """
    global _RELEASE_CFG

    _LOGGER.info('READING RELEASE CONFIG')
    _cfg = {
        'disable_checks': {},
        'disable_checks_pycodestyle': {},
    }

    _RELEASE_CFG = os.environ.get('PINI_RELEASE_CFG')
    _LOGGER.info(' - CFG FILE %s', _RELEASE_CFG)
    if _RELEASE_CFG:
        _file_cfg = File(_RELEASE_CFG).read_yml() or {}
        _LOGGER.info(' - FILE CFG %s', _file_cfg)
        _cfg = merge_dicts(_cfg, _file_cfg)
    return _cfg
