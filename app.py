from flask import Flask, render_template, request, jsonify
import yfinance as yf
import numpy as np
import pandas as pd
from scipy.optimize import minimize
import warnings
warnings.filterwarnings('ignore')

app = Flask(__name__)


def download_prices(tickers, period='2y'):
    if len(tickers) == 1:
        raw = yf.download(tickers[0], period=period, auto_adjust=True, progress=False)
        prices = raw[['Close']].rename(columns={'Close': tickers[0]})
    else:
        raw = yf.download(tickers, period=period, auto_adjust=True, progress=False)
        if isinstance(raw.columns, pd.MultiIndex):
            prices = raw['Close']
        else:
            prices = raw[['Close']].rename(columns={'Close': tickers[0]})
    return prices.dropna()


def port_ret(w, mu): return float(np.dot(w, mu))
def port_vol(w, sigma): return float(np.sqrt(np.dot(w.T, np.dot(sigma, w))))


def optimize(mu, sigma, objective='sharpe', max_w=1.0, target_ret=None, rf=0.05):
    n = len(mu)
    w0 = np.ones(n) / n
    bounds = [(0, max_w)] * n
    cons = [{'type': 'eq', 'fun': lambda w: w.sum() - 1}]

    if objective == 'target_return' and target_ret is not None:
        cons.append({'type': 'eq', 'fun': lambda w: np.dot(w, mu) - target_ret})
        fun = lambda w: np.dot(w.T, np.dot(sigma, w))
    elif objective == 'min_variance':
        fun = lambda w: np.dot(w.T, np.dot(sigma, w))
    else:
        fun = lambda w: -((np.dot(w, mu) - rf) / (np.sqrt(np.dot(w.T, np.dot(sigma, w))) + 1e-10))

    result = minimize(fun, w0, method='SLSQP', bounds=bounds, constraints=cons,
                      options={'ftol': 1e-10, 'maxiter': 2000})
    return result


def efficient_frontier(mu, sigma, max_w=1.0, n_pts=40):
    n = len(mu)
    w0 = np.ones(n) / n
    bounds = [(0, max_w)] * n

    mv = minimize(lambda w: np.dot(w.T, np.dot(sigma, w)), w0, method='SLSQP',
                  bounds=bounds, constraints=[{'type': 'eq', 'fun': lambda w: w.sum() - 1}],
                  options={'ftol': 1e-10, 'maxiter': 2000})
    mv_ret = float(np.dot(mv.x, mu)) if mv.success else float(mu.min())
    max_ret = float(mu.max())

    rets, vols = [], []
    for t in np.linspace(mv_ret, max_ret, n_pts):
        res = minimize(lambda w: np.dot(w.T, np.dot(sigma, w)), w0, method='SLSQP',
                       bounds=bounds,
                       constraints=[{'type': 'eq', 'fun': lambda w: w.sum() - 1},
                                    {'type': 'eq', 'fun': lambda w, t=t: np.dot(w, mu) - t}],
                       options={'ftol': 1e-10, 'maxiter': 2000})
        if res.success:
            ww = np.maximum(res.x, 0)
            rets.append(round(t, 4))
            vols.append(round(float(np.sqrt(np.dot(ww.T, np.dot(sigma, ww)))), 4))
    return rets, vols


def monte_carlo(mu, sigma, n=3000, rf=0.05):
    k = len(mu)
    rs, vs, ss = [], [], []
    for _ in range(n):
        w = np.random.dirichlet(np.ones(k))
        r = float(np.dot(w, mu))
        v = float(np.sqrt(np.dot(w.T, np.dot(sigma, w))))
        rs.append(round(r, 4))
        vs.append(round(v, 4))
        ss.append(round((r - rf) / v, 4) if v > 1e-10 else 0)
    return rs, vs, ss


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/optimize', methods=['POST'])
def api_optimize():
    try:
        data = request.json
        tickers = [t.strip().upper() for t in data.get('tickers', [])]
        objective = data.get('objective', 'sharpe')
        max_w = float(data.get('max_weight', 1.0))
        target_ret = data.get('target_return')
        if target_ret is not None:
            target_ret = float(target_ret)
        rf = float(data.get('risk_free_rate', 0.05))
        period = data.get('period', '2y')

        if len(tickers) < 2:
            return jsonify({'error': 'Please enter at least 2 tickers.'}), 400
        if len(tickers) > 15:
            return jsonify({'error': 'Maximum 15 tickers allowed.'}), 400

        min_needed = 1.0 / len(tickers)
        if max_w < min_needed:
            return jsonify({'error': f'Max weight too restrictive. Minimum: {min_needed:.1%}'}), 400

        prices = download_prices(tickers, period)
        if prices.empty:
            return jsonify({'error': 'Could not retrieve price data. Check ticker symbols.'}), 400

        available = [t for t in tickers if t in prices.columns]
        missing = [t for t in tickers if t not in prices.columns]
        if missing:
            return jsonify({'error': f'Invalid tickers: {", ".join(missing)}'}), 400

        prices = prices[available]
        if len(prices) < 30:
            return jsonify({'error': 'Insufficient historical data.'}), 400

        returns = prices.pct_change().dropna()
        mu = (returns.mean() * 252).values
        sigma = (returns.cov() * 252).values
        tickers = available

        # Main optimization
        res = optimize(mu, sigma, objective, max_w, target_ret, rf)
        if not res.success:
            return jsonify({'error': 'Optimization failed. Try relaxing constraints.'}), 400

        w = np.maximum(res.x, 0)
        w /= w.sum()
        opt_r = port_ret(w, mu)
        opt_v = port_vol(w, sigma)
        opt_s = (opt_r - rf) / opt_v if opt_v > 1e-10 else 0

        # Reference portfolios
        mv_res = optimize(mu, sigma, 'min_variance', max_w, rf=rf)
        mv_w = np.maximum(mv_res.x, 0); mv_w /= mv_w.sum()
        mv_r = port_ret(mv_w, mu); mv_v = port_vol(mv_w, sigma)

        ms_res = optimize(mu, sigma, 'sharpe', max_w, rf=rf)
        ms_w = np.maximum(ms_res.x, 0); ms_w /= ms_w.sum()
        ms_r = port_ret(ms_w, mu); ms_v = port_vol(ms_w, sigma)
        ms_s = (ms_r - rf) / ms_v if ms_v > 1e-10 else 0

        # Efficient frontier & Monte Carlo
        ef_r, ef_v = efficient_frontier(mu, sigma, max_w)
        mc_r, mc_v, mc_s = monte_carlo(mu, sigma, rf=rf)

        # Per-stock data
        stock_data = []
        for i, t in enumerate(tickers):
            stock_data.append({
                'ticker': t, 'weight': round(float(w[i]), 4),
                'expected_return': round(float(mu[i]), 4),
                'volatility': round(float(np.sqrt(sigma[i][i])), 4),
                'sharpe': round((float(mu[i]) - rf) / float(np.sqrt(sigma[i][i])), 4)
            })

        corr = returns.corr()

        return jsonify({
            'success': True, 'tickers': tickers,
            'weights': w.tolist(), 'stock_data': stock_data,
            'portfolio': {'return': round(opt_r, 4), 'volatility': round(opt_v, 4),
                          'sharpe': round(opt_s, 4), 'objective': objective},
            'efficient_frontier': {'returns': ef_r, 'volatilities': ef_v},
            'monte_carlo': {'returns': mc_r, 'volatilities': mc_v, 'sharpes': mc_s},
            'reference_points': {
                'min_variance': {'return': round(mv_r, 4), 'volatility': round(mv_v, 4), 'weights': mv_w.tolist()},
                'max_sharpe': {'return': round(ms_r, 4), 'volatility': round(ms_v, 4),
                               'sharpe': round(ms_s, 4), 'weights': ms_w.tolist()}
            },
            'correlation': {'tickers': tickers, 'matrix': corr.values.tolist()},
            'data_info': {'period': period, 'trading_days': len(returns)}
        })
    except Exception as e:
        import traceback; print(traceback.format_exc())
        return jsonify({'error': str(e)}), 500


if __name__ == '__main__':
    app.run(debug=True, port=5001)
