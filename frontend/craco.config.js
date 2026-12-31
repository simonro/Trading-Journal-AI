module.exports = {
  jest: {
    // lightweight-charts 5 and its canvas helper ship only ES modules, which CRA's Jest does not
    // transform inside node_modules. A function, because craco appends to arrays given as an object.
    configure: (jestConfig) => {
      jestConfig.transformIgnorePatterns = [
        '[/\\\\]node_modules[/\\\\](?!(lightweight-charts|fancy-canvas)[/\\\\]).+\\.(js|jsx|mjs|cjs|ts|tsx)$',
        '^.+\\.module\\.(css|sass|scss)$',
      ];
      return jestConfig;
    },
  },
  webpack: {
    configure: (webpackConfig) => {
      const findAndPatch = (rules) => {
        for (const rule of rules) {
          if (rule.oneOf) findAndPatch(rule.oneOf);
          if (
            rule.enforce === 'pre' &&
            rule.loader &&
            rule.loader.includes('source-map-loader')
          ) {
            rule.exclude = /node_modules/;
          }
        }
      };
      findAndPatch(webpackConfig.module.rules);
      return webpackConfig;
    },
  },
};
