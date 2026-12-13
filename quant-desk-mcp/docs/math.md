# The math

Daily log returns over `lookback_days`. Dollar exposures are $x_i = q_i P_i$, counting resting orders that would make them larger.

| Quantity | Formula |
|---|---|
| Covariance (RiskMetrics) | $\Sigma = \sum_k w_k\, r_{t-k} r_{t-k}^\top,\ \ w_k \propto (1-\lambda)\lambda^k,\ \lambda = 0.94$ |
| Portfolio sigma | $\sigma_p = \sqrt{x^\top \Sigma x}$ |
| VaR99, one day | $2.326\,\sigma_p$ |
| ES97.5, one day | $\sigma_p\,\varphi(1.96)/0.025 = 2.338\,\sigma_p$ |
| Risk contribution | $RC_i = x_i (\Sigma x)_i / \sigma_p$, and $\sum_i RC_i = \sigma_p$ |
| Historical VaR, ES | $P\&L_t = \sum_i x_i (e^{r_{t,i}} - 1)$, empirical 1% quantile and 2.5% tail mean |
| Crisis loss | $2.326 \times 2 \times \sum_i \lvert x_i\rvert \sigma_i$: vol doubles and diversification is gone |
| Volatility target size | $q = b\,E / (\sigma_i P_i)$, budget $b$ of equity $E$ |
| Expected cost | $\tfrac{1}{2}\text{spread} + Y \sigma_i \sqrt{Q/\text{ADV}}$, with $Y = 1$ |
| VaR test (Kupiec) | $LR = -2\ln\frac{(1-p)^{n-b}p^b}{(1-b/n)^{n-b}(b/n)^b} \sim \chi^2_1$ for $b$ breaches in $n$ days |

Parametric VaR assumes normal returns. Markets have fatter tails, so run `validate_var` on your own book and switch to `var_method = "historical"` if it fails.

Portfolio methods use a Ledoit and Wolf shrunk covariance. Risk parity is solved by cyclical coordinate descent, minimum variance by projected gradient, HRP with single linkage.
Black-Litterman starts from the returns a risk parity portfolio implies; a view with 50% confidence moves the estimate halfway.
