{
  description = ''
    Niriflow - A pure-CLI Deskflow/Synergy (v1.8) client designed for niri (Wayland).
  '';

  inputs = {
    nixpkgs.url = "nixpkgs";
  };

  outputs =
    { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      python = pkgs.python313;

      niriflow-protocol = python.pkgs.buildPythonPackage {
        pname = "niriflow-protocol";
        version = "1.0.2";
        src = ./packages/niriflow_protocol;
        format = "pyproject";
        nativeBuildInputs = with python.pkgs; [ hatchling ];
        propagatedBuildInputs = with python.pkgs; [ loguru ];
      };

      niriflow-client = python.pkgs.buildPythonApplication {
        pname = "niriflow-client";
        version = "0.1.5";
        src = ./packages/niriflow_client;
        format = "pyproject";

        nativeBuildInputs = [
          pkgs.makeWrapper
          python.pkgs.hatchling
        ];

        propagatedBuildInputs = [
          niriflow-protocol

          python.pkgs.evdev
          python.pkgs.loguru
          python.pkgs.platformdirs
          python.pkgs.typer
          python.pkgs.cryptography
          python.pkgs.questionary

          pkgs.libevdev
          pkgs.libxkbcommon
          pkgs.linuxHeaders
          pkgs.libinput
          pkgs.wl-clipboard
        ];

        postFixup = ''
          if [ -e "$out/bin/niriflow" ]; then
            wrapProgram $out/bin/niriflow \
              --set APP_VERSION "${niriflow-client.version}" \
              --set C_INCLUDE_PATH "${pkgs.linuxHeaders}/include:${pkgs.libevdev}/include/libevdev-1.0" \
              --set LIBRARY_PATH "${pkgs.libevdev}/lib" \
              --prefix LD_LIBRARY_PATH : "${pkgs.libevdev}/lib:${pkgs.libxkbcommon}/lib" \
              --prefix PATH : "${pkgs.wl-clipboard}/bin"
          else
            echo "Error: /bin/niriflow not found. Available files in $out/bin/:"
            ls $out/bin/
            exit 1
          fi
        '';

        meta.mainProgram = "niriflow";
      };
    in
    {
      packages.${system} = {
        default = niriflow-client;
        niriflow = niriflow-client;
        niriflow-client = niriflow-client;
        niriflow-protocol = niriflow-protocol;
      };

      apps.${system}.default = {
        type = "app";
        program = "${niriflow-client}/bin/niriflow";
      };
    };
}
