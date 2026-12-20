{
  description = "Umbod development tools";

  # This release supplies Python 3.14 and Helm 3, as required by Umbod.
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.11";

  outputs = { nixpkgs, ... }:
    let
      systems = [ "aarch64-darwin" "x86_64-darwin" "aarch64-linux" "x86_64-linux" ];
    in {
      devShells = nixpkgs.lib.genAttrs systems (system:
        let
          pkgs = import nixpkgs { inherit system; };
          pinnedBun = pkgs.bun.overrideAttrs (previous:
            let
              version = "1.5.0";
              archive = platform: hash: pkgs.fetchurl {
                url = "https://github.com/oven-sh/bun/releases/download/bun-v${version}/bun-${platform}.zip";
                inherit hash;
              };
              sources = {
                aarch64-darwin = archive "darwin-aarch64" "sha256-8ZTCyXwYzzseVbW+hrzG8x2PthThltomaYbfRAJ+bmc=";
                x86_64-darwin = archive "darwin-x64-baseline" "sha256-SmgMZ8JTTq1GRUbvMvVBp03mVZeQ/5h24CnpN9DfxOw=";
                aarch64-linux = archive "linux-aarch64" "sha256-JPAjC8twdHz0iSAZeiK6TgV9Z2NjgaOnZLanf3Bi8Vk=";
                x86_64-linux = archive "linux-x64" "sha256-qIJw1DASw90L9B8Zd691OFHDg7F5yImuHbqCLENTO44=";
              };
            in {
              inherit version;
              src = sources.${system};
              passthru = previous.passthru // { inherit sources; };
            });
          shellInputs = {
            packages = with pkgs; [
              bashInteractive
              git
              curl
              python314
              uv
              pinnedBun
              nodejs_22
              (docker_29.override { clientOnly = true; })
              docker-compose
              kubernetes-helm
              kind
              kubectl
              kubeconform
            ];

            # Keep uv on the pinned interpreter; dependencies remain in uv.lock.
            UV_PYTHON = "${pkgs.python314}/bin/python3.14";
            UV_PYTHON_DOWNLOADS = "never";
          };
        in {
          default = pkgs.mkShell shellInputs;
        });
    };
}
