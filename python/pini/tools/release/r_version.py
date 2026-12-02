"""Tools for managing release versions."""

from pini.utils import basic_repr, to_str

RELEASE_TYPES = ('major', 'minor', 'patch')


class PRVersion:
    """Represents a release version.

    This is defined by a 3 number string with value representing
    major/minor/patch indices (eg. 1.2.3).
    """

    def __init__(self, ver, mtime=None):
        """Constructor.

        Args:
            ver (str|int|float): version string (eg. 1.2.3, 1.2, 1)
            mtime (float): release time
        """

        _tokens = [int(_token) for _token in to_str(ver).split('.')]
        self.string = '.'.join(str(_token) for _token in _tokens)

        self.major = _tokens[0]
        self.minor = _tokens[1] if len(_tokens) > 1 else None
        self.patch = _tokens[2] if len(_tokens) > 2 else None
        self.cmp_str = '.'.join(f'{_val or 0:03d}' for _val in _tokens)
        self.mtime = mtime

    def to_str(self) -> str:
        """Get version as string.

        Returns:
            (str): version string
        """
        return self.string

    def to_next(self, type_):
        """Get next increment from this version.

        Args:
            type_ (str): increment type

        Returns:
            (PRVersion): next version
        """
        if type_ == 'major':
            _vals = self.major + 1, 0, 0
        elif type_ == 'minor':
            _vals = self.major, self.minor + 1, 0
        elif type_ == 'patch':
            _vals = self.major, self.minor, self.patch + 1
        else:
            raise ValueError(type_)
        return PRVersion('.'.join(str(_val) for _val in _vals))

    def __eq__(self, other):
        return self.cmp_str == other.cmp_str

    def __lt__(self, other):
        return self.cmp_str < other.cmp_str

    def __le__(self, other):
        return self.cmp_str <= other.cmp_str

    def __repr__(self):
        _ver_s = f'{self.major:d}.{self.minor:d}.{self.patch:d}'
        return basic_repr(self, _ver_s)


DEV_VER = PRVersion('999.0.0')
ZERO_VER = PRVersion('0.0.0')
