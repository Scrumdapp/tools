{
  description = "Generate pgroll migrations from Spring Data JPA / Hibernate entities";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = nixpkgs.legacyPackages.${system};
        python = pkgs.python312;
        pythonPackages = pkgs.python312Packages;
        pyyaml = pythonPackages.pyyaml;

        # Keep generated state (.venv, build, dist, coverage, ...) out of the store copy.
        source = nixpkgs.lib.cleanSourceWith {
          src = ./.;
          filter = path: type:
            let
              name = baseNameOf (toString path);
            in
            !(builtins.elem name [
              ".devenv"
              ".direnv"
              ".pytest_cache"
              ".venv"
              "venv"
              "__pycache__"
              "build"
              "dist"
              "result"
              ".coverage"
              "htmlcov"
            ])
            && !(nixpkgs.lib.hasPrefix "result-" name)
            && !(nixpkgs.lib.hasSuffix ".egg-info" name)
            && !(nixpkgs.lib.hasSuffix ".pyc" name);
        };

        package = pythonPackages.buildPythonApplication {
          pname = "pgroll-generator";
          version = "0.1.0";
          pyproject = true;
          src = source;
          build-system = [ pythonPackages.setuptools ];
          meta = with pkgs.lib; {
            description = "Generate pgroll migrations from Spring Data JPA / Hibernate entities";
            license = licenses.gpl3Only;
            mainProgram = "pgrollgen";
            platforms = platforms.unix;
          };
        };

        tests = pkgs.runCommand "pgroll-generator-tests" {
          nativeBuildInputs = [ python pyyaml ];
          PYTHONPATH = "${pyyaml}/${python.sitePackages}";
        } ''
          cp -r ${source} source
          chmod -R u+w source
          cd source
          python -m unittest discover -s tests -t . -v
          touch $out
        '';
      in
      {
        packages = {
          default = package;
          pgroll-generator = package;
        };

        apps = {
          default = {
            type = "app";
            program = "${package}/bin/pgrollgen";
            meta.description = "Generate pgroll migrations from JPA entities";
          };
          pgroll-generator = {
            type = "app";
            program = "${package}/bin/pgrollgen";
            meta.description = "Generate pgroll migrations from JPA entities";
          };
        };

        checks = {
          default = tests;
          package = package;
        };

        devShells.default = pkgs.mkShell {
          packages = [
            (python.withPackages (ps: [
              ps.pyyaml
              ps.pip
              ps.setuptools
              ps.wheel
            ]))
            pkgs.git
          ];
        };

        formatter = pkgs.nixfmt-rfc-style;
      });
}
