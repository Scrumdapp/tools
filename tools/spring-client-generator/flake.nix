{
  description = "Generate Spring (Kotlin) request services from OpenAPI specifications";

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

        # Keep generated state (.venv, Gradle output, coverage, ...) out of the store copy.
        source = nixpkgs.lib.cleanSourceWith {
          src = ./.;
          filter = path: type:
            let
              name = baseNameOf (toString path);
            in
            !(builtins.elem name [
              ".devenv"
              ".direnv"
              ".gradle"
              ".kotlin"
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
          pname = "spring-client-generator";
          version = "0.1.0";
          pyproject = true;
          src = source;
          build-system = [ pythonPackages.setuptools ];
          dependencies = [ pyyaml ];
          pythonImportsCheck = [ "springclientgen" ];
          meta = with pkgs.lib; {
            description = "Generate Spring (Kotlin) request services from OpenAPI specifications";
            license = licenses.gpl3Only;
            mainProgram = "springclientgen";
            platforms = platforms.unix;
          };
        };

        # Unit tests, including the check that the committed example output is current.
        # Compiling the generated Kotlin needs Maven Central, so it runs in CI instead.
        tests = pkgs.runCommand "spring-client-generator-tests" {
          nativeBuildInputs = [ (python.withPackages (ps: [ ps.pyyaml ])) ];
        } ''
          cp -r ${source} source
          chmod -R u+w source
          cd source
          python -m unittest discover -s tests -t . -v
          touch $out
        '';

        app = {
          type = "app";
          program = "${package}/bin/springclientgen";
          meta.description = "Generate Spring (Kotlin) request services from an OpenAPI specification";
        };
      in
      {
        packages = {
          default = package;
          spring-client-generator = package;
        };

        apps = {
          default = app;
          spring-client-generator = app;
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
            # Compile and test the generated Kotlin in examples/petstore.
            pkgs.gradle
            pkgs.jdk21
            pkgs.git
          ];
        };

        formatter = pkgs.nixfmt-rfc-style;
      });
}
