# Preserve the artifact's original compiler, BusyBox and Java package set.
{ artifactSource }:
let
  nixpkgs = builtins.fetchTarball {
    url = "https://github.com/NixOS/nixpkgs/archive/c0bebd16e69e631ac6e52d6eb439daba28ac50cd.tar.gz";
    sha256 = "1fbhkqm8cnsxszw4d4g0402vwsi75yazxkpfx3rdvln4n6s68saf";
  };
  pkgs = import nixpkgs { config = {}; overlays = []; };
  source = /. + artifactSource;
in {
  inherit (pkgs) busybox jdk21_headless;
  lmbench = pkgs.callPackage ./lmbench.nix {};
  micro = pkgs.stdenv.mkDerivation {
    pname = "corten-artifact-microbenchmarks";
    version = "1";
    src = pkgs.lib.fileset.toSource {
      root = source;
      fileset = pkgs.lib.fileset.unions [
        (source + /scale) (source + /scale_old) (source + /scripts)
      ];
    };
    nativeBuildInputs = [ pkgs.jdk21_headless ];
    buildInputs = [ pkgs.glibc pkgs.glibc.static ];
    dontConfigure = true;
    dontInstall = true;
    dontFixup = true;
    buildPhase = ''
      mkdir -p $out/scale $out/scale_old
      for suite in scale scale_old; do
        for file in "$suite"/*.c; do
          $CC "$file" -o "$out/$suite/$(basename "$file" .c)" -O3 -static
        done
        for file in "$suite"/*.java; do
          if test -f "$file"; then javac -g "$file" -d "$out/$suite"; fi
        done
      done
      cp -a scripts/. $out/
      chmod +x $out/*.sh
    '';
  };
}
