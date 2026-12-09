# The box's Node. Every use takes this package, so the major below alone moves the
# box. Renovate raises it once the next major is LTS; that is a major update, so it
# comes as a pull request that does not merge itself.
pkgs:
let
  # renovate: datasource=node-version depName=node versioning=node
  major = "26";
in
pkgs."nodejs_${major}"
