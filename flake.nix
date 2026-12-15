{
  description = "Scrumdapp tools — aggregate flake for every tool in this repository";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";

    # Register every tool by adding one input per tool directory:
    #
    #   jsonfmt.url = "path:./tools/jsonfmt";
    #
    # The tool must then also be listed in `toolInputs` below, otherwise its
    # package and runnable app are not exposed by this flake.
    pgroll-generator.url = "path:./tools/pgroll-generator";
    pgroll-generator.inputs.nixpkgs.follows = "nixpkgs";
    pgroll-generator.inputs.flake-utils.follows = "flake-utils";
    spring-client-generator.url = "path:./tools/spring-client-generator";
    spring-client-generator.inputs.nixpkgs.follows = "nixpkgs";
    spring-client-generator.inputs.flake-utils.follows = "flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils, ... }@inputs:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = nixpkgs.legacyPackages.${system};

        # Every tool in ./tools/<tool> with its own flake.
        # Add new tools here as well as to `inputs` above.
        toolInputs = {
          # jsonfmt = inputs.jsonfmt;
          pgroll-generator = inputs.pgroll-generator;
          spring-client-generator = inputs.spring-client-generator;
        };

        # The packaged (buildable) version of each tool.
        packages = builtins.mapAttrs
          (_: tool: tool.packages.${system}.default)
          toolInputs;

        # Forward each tool's test check so `nix flake check` runs the unit
        # suites, not just the package builds.
        toolChecks = builtins.mapAttrs
          (_: tool: tool.checks.${system}.default)
          toolInputs;

        # Keep generated state out of any source copy used by this flake.
        source = nixpkgs.lib.cleanSourceWith {
          src = ./.;
          filter = path: type:
            let
              name = baseNameOf (toString path);
            in
            !(builtins.elem name [
              ".venv"
              "venv"
              ".coverage"
              "htmlcov"
              "__pycache__"
              "result"
            ])
            && !(nixpkgs.lib.hasPrefix "result-" name);
        };

        # The packaged (runnable) version of each tool.
        # Uses the tool's own `apps.<system>.default` when it defines one and
        # otherwise runs the default package's main program.
        apps = builtins.mapAttrs
          (name: tool:
            tool.apps.${system}.default or {
              type = "app";
              program = "${tool.packages.${system}.default}/bin/${
                tool.packages.${system}.default.meta.mainProgram or name
              }";
            })
          toolInputs;
      in
      {
        inherit packages apps;

        # `nix flake check` builds every registered tool's tests.
        checks = toolChecks;

        devShells.default = pkgs.mkShell {
          packages = with pkgs; [ git nix ];
        };
      });
}
