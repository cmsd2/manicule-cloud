# SQLite's library, newer than Amazon Linux 2023's 3.40.0, which segfaults
# in FTS5 when a LIKE of fewer than 3 characters is ANDed with a longer one.
# Built by install-sqlite.sh from the pinned upstream source, and locked
# with dnf versionlock.  It replaces the system's sqlite-libs: everything
# that uses SQLite links libsqlite3.so.0, which any 3.x provides.
%global debug_package %{nil}
%global tarball sqlite-autoconf-3550000

Name:           sqlite-libs
Version:        3.55.0
Release:        1.manicule%{?dist}
Summary:        SQLite library (Manicule build of the upstream release)
License:        blessing
URL:            https://www.sqlite.org/
Source0:        https://www.sqlite.org/2026/%{tarball}.tar.gz
BuildRequires:  gcc

%description
The SQLite library, built from the upstream amalgamation with the options
Amazon Linux uses, including FTS5.

%prep
%setup -q -n %{tarball}

%build
gcc %{optflags} -fPIC -shared -Wl,-soname,libsqlite3.so.0 \
  -DSQLITE_THREADSAFE=1 -DSQLITE_ENABLE_FTS5 -DSQLITE_ENABLE_FTS4 -DSQLITE_ENABLE_FTS3_PARENTHESIS \
  -DSQLITE_ENABLE_RTREE -DSQLITE_ENABLE_COLUMN_METADATA -DSQLITE_ENABLE_DBSTAT_VTAB \
  -DSQLITE_ENABLE_UNLOCK_NOTIFY -DSQLITE_SECURE_DELETE \
  -o libsqlite3.so.0.8.6 sqlite3.c -lpthread -ldl -lm

%install
install -D -m 0755 libsqlite3.so.0.8.6 %{buildroot}%{_libdir}/libsqlite3.so.0.8.6
ln -s libsqlite3.so.0.8.6 %{buildroot}%{_libdir}/libsqlite3.so.0

%files
%{_libdir}/libsqlite3.so.0
%{_libdir}/libsqlite3.so.0.8.6
