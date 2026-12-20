from datetime import datetime, timedelta
from typing import cast

import pytest

from vnpy.trader.constant import Direction, Exchange, Interval, Offset, Status
from vnpy.trader.object import BarData, OrderData, TradeData

import vnpy_portfoliostrategy.backtesting as backtesting_module
from vnpy_portfoliostrategy.backtesting import BacktestingEngine, INTERVAL_DELTA_MAP
from vnpy_portfoliostrategy.strategies.pair_trading_strategy import PairTradingStrategy
from vnpy_portfoliostrategy.template import StrategyTemplate


RB_SYMBOL: str = "rb2501"
AG_SYMBOL: str = "ag2506"
RB: str = f"{RB_SYMBOL}.{Exchange.SHFE.value}"
AG: str = f"{AG_SYMBOL}.{Exchange.SHFE.value}"


def make_bar(
    symbol: str,
    dt: datetime,
    open_price: float,
    high_price: float,
    low_price: float,
    close_price: float,
    interval: Interval = Interval.MINUTE,
) -> BarData:
    return BarData(
        symbol=symbol,
        exchange=Exchange.SHFE,
        datetime=dt,
        interval=interval,
        volume=1,
        open_price=open_price,
        high_price=high_price,
        low_price=low_price,
        close_price=close_price,
        gateway_name="BACKTESTING",
    )


class TargetOnceStrategy(StrategyTemplate):
    def __init__(
        self,
        strategy_engine: object,
        strategy_name: str,
        vt_symbols: list[str],
        setting: dict,
    ) -> None:
        super().__init__(strategy_engine, strategy_name, vt_symbols, setting)
        self.pos_at_bar: list[tuple[float, float]] = []
        self.trade_count_at_bar: list[int] = []

    def on_init(self) -> None:
        return

    def on_bars(self, bars: dict[str, BarData]) -> None:
        engine: BacktestingEngine = cast(BacktestingEngine, self.strategy_engine)
        self.pos_at_bar.append((self.get_pos(RB), self.get_pos(AG)))
        self.trade_count_at_bar.append(engine.trade_count)
        if self.trading and engine.trade_count == 0 and RB in bars and AG in bars:
            self.set_target(RB, 1)
            self.set_target(AG, -2)
            self.rebalance_portfolio(bars)


class TestPortfolioBacktesting:
    def test_targets_fill_on_next_bar(self) -> None:
        # new_bars 先撮合再回调。第一根只按下单价发单，第二根才成交。
        t1: datetime = datetime(2024, 1, 2, 9, 0)
        t2: datetime = datetime(2024, 1, 2, 9, 1)
        t3: datetime = datetime(2024, 1, 2, 9, 2)
        bars: list[BarData] = [
            make_bar(RB_SYMBOL, t1, 100, 100, 100, 100),
            make_bar(AG_SYMBOL, t1, 200, 200, 200, 200),
            make_bar(RB_SYMBOL, t2, 100, 101, 99, 100),
            make_bar(AG_SYMBOL, t2, 200, 201, 199, 200),
            make_bar(RB_SYMBOL, t3, 100, 100, 100, 100),
            make_bar(AG_SYMBOL, t3, 200, 200, 200, 200),
        ]

        logs: list[str] = []

        def swallow_output(msg: str) -> None:
            logs.append(msg)

        engine: BacktestingEngine = BacktestingEngine()
        engine.output = swallow_output  # type: ignore[method-assign]
        engine.set_parameters(
            vt_symbols=[RB, AG],
            interval=Interval.MINUTE,
            start=datetime(2024, 1, 2),
            rates={RB: 0, AG: 0},
            slippages={RB: 0, AG: 0},
            sizes={RB: 10, AG: 15},
            priceticks={RB: 1, AG: 1},
            capital=1_000_000,
            end=datetime(2024, 1, 2, 15, 0),
        )
        engine.add_strategy(TargetOnceStrategy, {})
        for bar in bars:
            engine.dts.add(bar.datetime)
            engine.history_data[(bar.datetime, bar.vt_symbol)] = bar
        engine.run_backtesting()

        strategy: TargetOnceStrategy = cast(TargetOnceStrategy, engine.strategy)
        assert strategy.pos_at_bar == [(0, 0), (1, -2), (1, -2)], logs
        assert strategy.trade_count_at_bar == [0, 2, 2], logs
        assert strategy.get_pos(RB) == 1
        assert strategy.get_pos(AG) == -2
        assert strategy.get_target(RB) == 1
        assert strategy.get_target(AG) == -2
        assert engine.trade_count == 2
        assert engine.datetime == t3

        orders: list[OrderData] = list(engine.limit_orders.values())
        assert len(orders) == 2
        assert orders[0].vt_symbol == RB
        assert orders[0].direction == Direction.LONG
        assert orders[0].offset == Offset.OPEN
        assert orders[0].volume == 1
        assert orders[0].price == 100
        assert orders[0].status == Status.ALLTRADED
        assert orders[1].vt_symbol == AG
        assert orders[1].direction == Direction.SHORT
        assert orders[1].offset == Offset.OPEN
        assert orders[1].volume == 2
        assert orders[1].price == 200
        assert orders[1].status == Status.ALLTRADED

        trades: list[TradeData] = list(engine.trades.values())
        assert [trade.vt_symbol for trade in trades] == [RB, AG]
        assert trades[0].direction == Direction.LONG
        assert trades[0].offset == Offset.OPEN
        assert trades[0].volume == 1
        assert trades[0].price == 100
        assert trades[0].datetime == t2
        assert trades[1].direction == Direction.SHORT
        assert trades[1].offset == Offset.OPEN
        assert trades[1].volume == 2
        assert trades[1].price == 200
        assert trades[1].datetime == t2


class RecordingWarmupStrategy(StrategyTemplate):
    days: int = 1
    fail_on_init_bar: bool = False
    parameters: list[str] = ["days", "fail_on_init_bar"]

    def __init__(
        self,
        strategy_engine: object,
        strategy_name: str,
        vt_symbols: list[str],
        setting: dict,
    ) -> None:
        super().__init__(strategy_engine, strategy_name, vt_symbols, setting)
        self.events: list[tuple[datetime, bool, bool, tuple[str, ...]]] = []
        self.count_after_load_bars: int = -1

    def on_init(self) -> None:
        self.load_bars(self.days)
        self.count_after_load_bars = len(self.events)

    def on_bars(self, bars: dict[str, BarData]) -> None:
        dt: datetime = next(iter(bars.values())).datetime
        self.events.append((dt, self.inited, self.trading, tuple(sorted(bars.keys()))))
        if self.fail_on_init_bar and not self.inited:
            raise RuntimeError("warmup failed")


def create_engine(
    interval: Interval,
    start: datetime,
    end: datetime,
) -> tuple[BacktestingEngine, list[str]]:
    logs: list[str] = []

    def swallow_output(msg: str) -> None:
        logs.append(msg)

    engine: BacktestingEngine = BacktestingEngine()
    # 测试替换引擎输出方法以捕获日志，mypy 默认禁止给实例方法重新赋值。
    engine.output = swallow_output  # type: ignore[method-assign]
    engine.set_parameters(
        vt_symbols=[RB, AG],
        interval=interval,
        start=start,
        rates={RB: 0, AG: 0},
        slippages={RB: 0, AG: 0},
        sizes={RB: 10, AG: 15},
        priceticks={RB: 1, AG: 1},
        capital=1_000_000,
        end=end,
    )
    return engine, logs


def populate_history(engine: BacktestingEngine, bars: list[BarData]) -> None:
    for bar in bars:
        engine.dts.add(bar.datetime)
        engine.history_data[(bar.datetime, bar.vt_symbol)] = bar


class TestPortfolioWarmup:
    def test_load_bars_queries_before_start_and_sync_replays(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        start: datetime = datetime(2024, 1, 10, 9, 0)
        end: datetime = datetime(2024, 1, 10, 15, 0)
        calls: list[tuple[str, Interval, datetime, datetime]] = []

        pre_t1: datetime = datetime(2024, 1, 9, 14, 58)
        pre_t2: datetime = datetime(2024, 1, 9, 14, 59)
        main_t1: datetime = datetime(2024, 1, 10, 9, 0)
        main_t2: datetime = datetime(2024, 1, 10, 9, 1)

        pre_store: dict[str, list[BarData]] = {
            RB: [
                make_bar(RB_SYMBOL, pre_t1, 100, 100, 100, 100),
                make_bar(RB_SYMBOL, pre_t2, 101, 101, 101, 101),
            ],
            AG: [
                make_bar(AG_SYMBOL, pre_t1, 200, 200, 200, 200),
            ],
        }

        def fake_load_bar_data(
            vt_symbol: str,
            interval: Interval,
            q_start: datetime,
            q_end: datetime,
        ) -> list[BarData]:
            calls.append((vt_symbol, interval, q_start, q_end))
            return pre_store.get(vt_symbol, [])

        monkeypatch.setattr(backtesting_module, "load_bar_data", fake_load_bar_data)

        engine, _ = create_engine(Interval.MINUTE, start, end)
        engine.add_strategy(RecordingWarmupStrategy, {"days": 1})
        populate_history(
            engine,
            [
                make_bar(RB_SYMBOL, main_t1, 102, 102, 102, 102),
                make_bar(AG_SYMBOL, main_t1, 202, 202, 202, 202),
                make_bar(RB_SYMBOL, main_t2, 103, 103, 103, 103),
                make_bar(AG_SYMBOL, main_t2, 203, 203, 203, 203),
            ],
        )

        engine.run_backtesting()

        expected_start: datetime = start - timedelta(days=1)
        expected_end: datetime = start - INTERVAL_DELTA_MAP[Interval.MINUTE]
        assert calls == [
            (RB, Interval.MINUTE, expected_start, expected_end),
            (AG, Interval.MINUTE, expected_start, expected_end),
        ]

        strategy: RecordingWarmupStrategy = cast(RecordingWarmupStrategy, engine.strategy)
        assert strategy.count_after_load_bars == 2
        assert strategy.events == [
            (pre_t1, False, False, (AG, RB)),
            (pre_t2, False, False, (RB,)),
            (main_t1, True, True, (AG, RB)),
            (main_t2, True, True, (AG, RB)),
        ]
        assert list(engine.daily_results.keys()) == [main_t1.date()]
        assert (pre_t1, RB) not in engine.history_data
        assert pre_t1 not in engine.dts

    def test_daily_interval_uses_engine_interval_when_strategy_omits_it(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        start: datetime = datetime(2024, 2, 1)
        end: datetime = datetime(2024, 2, 2)
        calls: list[tuple[str, Interval, datetime, datetime]] = []

        def fake_load_bar_data(
            vt_symbol: str,
            interval: Interval,
            q_start: datetime,
            q_end: datetime,
        ) -> list[BarData]:
            calls.append((vt_symbol, interval, q_start, q_end))
            return [
                make_bar(
                    vt_symbol.split(".")[0],
                    datetime(2024, 1, 31),
                    100,
                    100,
                    100,
                    100,
                    interval=interval,
                )
            ]

        monkeypatch.setattr(backtesting_module, "load_bar_data", fake_load_bar_data)

        engine, _ = create_engine(Interval.DAILY, start, end)
        engine.add_strategy(RecordingWarmupStrategy, {"days": 5})
        populate_history(
            engine,
            [
                make_bar(RB_SYMBOL, datetime(2024, 2, 1), 101, 101, 101, 101, interval=Interval.DAILY),
                make_bar(AG_SYMBOL, datetime(2024, 2, 1), 201, 201, 201, 201, interval=Interval.DAILY),
            ],
        )

        engine.run_backtesting()

        assert calls == [
            (RB, Interval.DAILY, datetime(2024, 1, 27), datetime(2024, 1, 31)),
            (AG, Interval.DAILY, datetime(2024, 1, 27), datetime(2024, 1, 31)),
        ]
        strategy: RecordingWarmupStrategy = cast(RecordingWarmupStrategy, engine.strategy)
        assert strategy.events == [
            (datetime(2024, 1, 31), False, False, (AG, RB)),
            (datetime(2024, 2, 1), True, True, (AG, RB)),
        ]

    def test_first_day_of_month_and_zero_days_do_not_consume_main_range(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[tuple] = []

        def fake_load_bar_data(*args: object) -> list[BarData]:
            calls.append(args)
            return []

        monkeypatch.setattr(backtesting_module, "load_bar_data", fake_load_bar_data)

        engine, _ = create_engine(Interval.MINUTE, datetime(2024, 2, 1), datetime(2024, 2, 2))
        engine.add_strategy(RecordingWarmupStrategy, {"days": 0})
        t1: datetime = datetime(2024, 2, 1, 9, 0)
        t2: datetime = datetime(2024, 2, 2, 9, 0)
        populate_history(
            engine,
            [
                make_bar(RB_SYMBOL, t1, 100, 100, 100, 100),
                make_bar(RB_SYMBOL, t2, 101, 101, 101, 101),
            ],
        )

        engine.run_backtesting()

        assert calls == []
        strategy: RecordingWarmupStrategy = cast(RecordingWarmupStrategy, engine.strategy)
        assert strategy.events == [
            (t1, True, True, (RB,)),
            (t2, True, True, (RB,)),
        ]

    def test_cross_month_same_day_and_short_history_no_duplicate_replay(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(backtesting_module, "load_bar_data", lambda *args: [])

        engine, _ = create_engine(Interval.DAILY, datetime(2024, 1, 15), datetime(2024, 3, 15))
        engine.add_strategy(RecordingWarmupStrategy, {"days": 10})
        d1: datetime = datetime(2024, 1, 15)
        d2: datetime = datetime(2024, 2, 15)
        d3: datetime = datetime(2024, 3, 15)
        populate_history(
            engine,
            [
                make_bar(RB_SYMBOL, d1, 100, 100, 100, 100, interval=Interval.DAILY),
                make_bar(RB_SYMBOL, d2, 101, 101, 101, 101, interval=Interval.DAILY),
                make_bar(RB_SYMBOL, d3, 102, 102, 102, 102, interval=Interval.DAILY),
            ],
        )

        engine.run_backtesting()

        strategy: RecordingWarmupStrategy = cast(RecordingWarmupStrategy, engine.strategy)
        assert strategy.events == [
            (d1, True, True, (RB,)),
            (d2, True, True, (RB,)),
            (d3, True, True, (RB,)),
        ]

    def test_warmup_exception_propagates_before_inited(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pre_t: datetime = datetime(2024, 1, 9, 14, 59)
        monkeypatch.setattr(
            backtesting_module,
            "load_bar_data",
            lambda vt_symbol, *args: [make_bar(RB_SYMBOL, pre_t, 100, 100, 100, 100)]
            if vt_symbol == RB
            else [],
        )

        engine, _ = create_engine(Interval.MINUTE, datetime(2024, 1, 10, 9, 0), datetime(2024, 1, 10, 15, 0))
        engine.add_strategy(RecordingWarmupStrategy, {"days": 1, "fail_on_init_bar": True})
        populate_history(engine, [make_bar(RB_SYMBOL, datetime(2024, 1, 10, 9, 0), 101, 101, 101, 101)])

        with pytest.raises(RuntimeError, match="warmup failed"):
            engine.run_backtesting()

        strategy: RecordingWarmupStrategy = cast(RecordingWarmupStrategy, engine.strategy)
        assert not strategy.inited
        assert not strategy.trading
        assert len(strategy.events) == 1

    def test_clear_data_and_rerun_reset_engine_and_strategy_state(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pre_t: datetime = datetime(2024, 1, 9, 14, 59)
        main_t: datetime = datetime(2024, 1, 10, 9, 0)
        monkeypatch.setattr(
            backtesting_module,
            "load_bar_data",
            lambda vt_symbol, *args: [make_bar(RB_SYMBOL, pre_t, 99, 99, 99, 99)]
            if vt_symbol == RB
            else [],
        )

        engine, _ = create_engine(Interval.MINUTE, main_t, datetime(2024, 1, 10, 15, 0))
        engine.add_strategy(RecordingWarmupStrategy, {"days": 1})
        populate_history(engine, [make_bar(AG_SYMBOL, main_t, 200, 200, 200, 200)])

        engine.run_backtesting()
        # 预热期间不应把 RB 写入 self.bars，因此正式回放仅存在 AG。
        assert set(engine.bars.keys()) == {AG}
        assert engine.datetime == main_t

        engine.clear_data()
        assert engine.bars == {}
        assert engine.datetime == datetime(1970, 1, 1)
        assert engine.days == 0

        # 复用同一策略实例重跑时，第二轮预热必须仍处于未初始化、禁止交易状态。
        strategy: RecordingWarmupStrategy = cast(RecordingWarmupStrategy, engine.strategy)
        strategy.events.clear()
        engine.run_backtesting()
        assert strategy.events == [
            (pre_t, False, False, (RB,)),
            (main_t, True, True, (AG,)),
        ]
        assert engine.limit_order_count == 0

    def test_pair_trading_strategy_warms_up_before_start(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        start: datetime = datetime(2024, 1, 10, 9, 0)
        end: datetime = datetime(2024, 1, 10, 9, 10)
        pre_bars: dict[str, list[BarData]] = {RB: [], AG: []}
        # PairTradingStrategy 在 (minute + 1) % 5 == 0 时采样价差，准备 105 根分钟线预热满 boll_window=20。
        for i in range(105):
            dt: datetime = datetime(2024, 1, 9, 13, 0) + timedelta(minutes=i)
            price: float = 100 + ((i // 5) % 3) * 0.5
            pre_bars[RB].append(make_bar(RB_SYMBOL, dt, price, price, price, price))
            pre_bars[AG].append(make_bar(AG_SYMBOL, dt, 100, 100, 100, 100))

        monkeypatch.setattr(
            backtesting_module,
            "load_bar_data",
            lambda vt_symbol, *args: pre_bars.get(vt_symbol, []),
        )

        engine, _ = create_engine(Interval.MINUTE, start, end)
        engine.add_strategy(PairTradingStrategy, {"boll_window": 20})
        t_signal: datetime = datetime(2024, 1, 10, 9, 4)
        t_fill: datetime = datetime(2024, 1, 10, 9, 5)
        populate_history(
            engine,
            [
                make_bar(RB_SYMBOL, t_signal, 120, 120, 120, 120),
                make_bar(AG_SYMBOL, t_signal, 100, 100, 100, 100),
                make_bar(RB_SYMBOL, t_fill, 120, 120, 120, 120),
                make_bar(AG_SYMBOL, t_fill, 100, 100, 100, 100),
            ],
        )

        engine.run_backtesting()

        strategy: PairTradingStrategy = cast(PairTradingStrategy, engine.strategy)
        assert strategy.spread_count == 22
        assert engine.trade_count == 2
        assert [trade.datetime for trade in engine.trades.values()] == [t_fill, t_fill]
