#!/bin/sh
# Turns the packages of a release into signed repositories for apt, dnf/zypper and pacman.
#   packaging/repos.sh PACKAGES_DIR SITE_DIR BASE_URL
# Needs a secret key in the GnuPG keyring, and: apt-utils dpkg-dev createrepo-c rpm pacman-package-manager
set -eu
pk=$(cd "$1" && pwd); mkdir -p "$2"; site=$(cd "$2" && pwd); url=${3%/}
name=yandexdisk-engine
version=$(dpkg-deb -f "$pk/$name.deb" Version)
key=$(gpg --list-secret-keys --with-colons | awk -F: '$1=="fpr"{print $10; exit}')
[ -n "$key" ] || { echo "No secret key in the keyring" >&2; exit 1; }
sign() { gpg --batch --yes --pinentry-mode loopback --passphrase "${GPG_PASSPHRASE:-}" --local-user "$key" "$@"; }

gpg --export "$key" > "$site/yandexdisk.gpg"
gpg --armor --export "$key" > "$site/yandexdisk.asc"

# apt
mkdir -p "$site/deb"
cp "$pk/$name.deb" "$site/deb/${name}_${version}_all.deb"
(cd "$site/deb"
 dpkg-scanpackages --multiversion . /dev/null > Packages 2>/dev/null
 gzip -9nk Packages
 apt-ftparchive -o APT::FTPArchive::Release::Origin=yandexdisk -o APT::FTPArchive::Release::Label=yandexdisk \
     -o APT::FTPArchive::Release::Suite=stable release . > "$site/Release.tmp"
 mv "$site/Release.tmp" Release
 sign --clearsign -o InRelease Release
 sign --armor --detach-sign -o Release.gpg Release)

# dnf and zypper
mkdir -p "$site/rpm"
cp "$pk/$name.rpm" "$site/rpm/$name-$version-1.noarch.rpm"
rpmsign --define "_gpg_name $key" --define "__gpg $(command -v gpg)" \
    --define "_gpg_sign_cmd_extra_args --batch --pinentry-mode loopback --passphrase '${GPG_PASSPHRASE:-}'" \
    --addsign "$site/rpm/$name-$version-1.noarch.rpm" > /dev/null
createrepo_c -q "$site/rpm"
sign --armor --detach-sign -o "$site/rpm/repodata/repomd.xml.asc" "$site/rpm/repodata/repomd.xml"
cat > "$site/rpm/yandexdisk.repo" <<EOF
[yandexdisk]
name=yandexdisk
baseurl=$url/rpm
enabled=1
gpgcheck=1
repo_gpgcheck=1
gpgkey=$url/yandexdisk.asc
EOF

# pacman
mkdir -p "$site/arch"
file="$name-$version-1-any.pkg.tar.zst"
cp "$pk/$name.pkg.tar.zst" "$site/arch/$file"
sign --detach-sign -o "$site/arch/$file.sig" "$site/arch/$file"
(cd "$site/arch"
 repo-add -q yandexdisk.db.tar.gz "$file"
 rm -f yandexdisk.db yandexdisk.files *.old
 mv yandexdisk.db.tar.gz yandexdisk.db; mv yandexdisk.files.tar.gz yandexdisk.files
 for f in yandexdisk.db yandexdisk.files; do sign --detach-sign -o "$f.sig" "$f"; done)

cat > "$site/index.html" <<EOF
<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>yandexdisk packages</title>
<style>body{font:16px/1.55 system-ui,sans-serif;max-width:46rem;margin:3rem auto;padding:0 1.2rem;color:#1d2433;background:#f7f8fa}
h1{font-size:1.7rem}h2{font-size:1.1rem;margin-top:2rem}pre{background:#fff;border:1px solid #dfe3ea;border-radius:6px;padding:.9rem;overflow:auto;font-size:.86rem}
a{color:#2f62d9}@media(prefers-color-scheme:dark){body{background:#1b1f28;color:#e4e7ec}pre{background:#232834;border-color:#323947}a{color:#8fb0ff}}</style>
<h1>yandexdisk packages</h1>
<p>Signed repositories of <a href="https://github.com/bayramkotan/yandexdisk">yandexdisk-engine</a> $version. Updates come with the rest of the system.
Key: <code>$key</code></p>
<h2>Debian, Ubuntu, Mint</h2>
<pre>sudo curl -fsSLo /etc/apt/keyrings/yandexdisk.gpg $url/yandexdisk.gpg
echo "deb [signed-by=/etc/apt/keyrings/yandexdisk.gpg] $url/deb ./" | sudo tee /etc/apt/sources.list.d/yandexdisk.list
sudo apt update &amp;&amp; sudo apt install yandexdisk-engine</pre>
<h2>Fedora</h2>
<pre>sudo curl -fsSLo /etc/yum.repos.d/yandexdisk.repo $url/rpm/yandexdisk.repo
sudo dnf install yandexdisk-engine</pre>
<h2>openSUSE</h2>
<pre>sudo zypper addrepo $url/rpm/yandexdisk.repo
sudo zypper install yandexdisk-engine</pre>
<h2>Arch, CachyOS, Manjaro</h2>
<pre>curl -fsSL $url/yandexdisk.asc | sudo pacman-key --add -
sudo pacman-key --lsign-key $key
printf '[yandexdisk]\nServer = $url/arch\n' | sudo tee -a /etc/pacman.conf
sudo pacman -Sy yandexdisk-engine</pre>
</html>
EOF
echo "Repositories for $name $version in $site"
