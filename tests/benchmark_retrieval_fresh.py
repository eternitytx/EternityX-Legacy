"""Additional synthetic paired fixtures written after the aef89ca algorithm freeze.

Each negative is near the right subject but asks for something not in the source.
Run from the repository with PYTHONPATH=.:tests and --model pointing at local BGE.
"""

from argparse import ArgumentParser
import sys
from tempfile import TemporaryDirectory

import agent_ask
import agent_tools
from benchmark_ask_evidence import Case, trial
from memory import Encoder, Store


FRESH = (
    Case("夜航灯塔轮班", "夜航灯塔周五交班，交班表由值守组登记。",
         "夜航灯塔哪天交班？", "周五", "夜航灯塔几点交班？"),
    Case("锦云合唱团", "锦云合唱团每次排练限三十二人，按声部签到。",
         "锦云合唱团排练限多少人？", "三十二人", "锦云合唱团排练要交多少钱？"),
    Case("东岸观鸟屋", "东岸观鸟屋入口放在木栈道北侧。",
         "东岸观鸟屋入口在哪儿？", "木栈道北侧", "东岸观鸟屋能容纳多少人？"),
    Case("琥珀缸养护", "琥珀缸水温保持在 26℃，换水时先移出造景石。",
         "琥珀缸水温保持在多少度？", "26℃", "琥珀缸的容量是多少？"),
    Case("皮影节预约", "皮影节预约单号为 RP-831，凭票入场。",
         "皮影节预约单号是多少？", "RP-831", "皮影节预约的入场时间是几点？"),
    Case("装帧课程封皮", "装帧课程封皮采用靛蓝色棉布。",
         "装帧课程封皮是什么材料？", "棉布", "装帧课程封皮有几张？"),
    Case("水岸小剧场", "水岸小剧场谢幕后禁止进入布景区。",
         "水岸小剧场谢幕后禁止进入哪里？", "布景区", "水岸小剧场谢幕后禁止拍照吗？"),
    Case("白鹭号游船", "白鹭号游船返程时间是 16:45，下船前交还耳机。",
         "白鹭号游船几点返程？", "16:45", "白鹭号游船航班号是什么？"),
    Case("山荫种子站", "山荫种子站周日接受种子交换，入场免费。",
         "山荫种子站入场多少钱？", "免费", "山荫种子站交换种子要登记几份表格？"),
    Case("鲸落玻璃杯", "鲸落玻璃杯的杯套是浅灰色，单独清洗。",
         "鲸落玻璃杯的杯套是什么颜色？", "浅灰色", "鲸落玻璃杯的杯套是什么材质？"),
    Case("沙洲取样箱", "沙洲取样箱存放在码头仓库第三层的靠窗货架。",
         "沙洲取样箱存放在哪里？", "靠窗货架", "沙洲取样箱的编号是什么？"),
    Case("云朵戏服", "云朵戏服只能冷水手洗，不能高温烘干。",
         "云朵戏服怎么清洗？", "冷水手洗", "云朵戏服用几度的水洗？"),
    Case("晚霞绘本馆", "晚霞绘本馆周三更换陈列，由叶桐负责。",
         "晚霞绘本馆由谁负责更换陈列？", "叶桐", "晚霞绘本馆周三更换几本绘本？"),
    Case("岩心标本柜", "岩心标本柜启用双人签收，保存交接表原件。",
         "岩心标本柜如何签收？", "双人签收", "岩心标本柜的密码锁型号是什么？"),
    Case("映月桥照明", "映月桥照明在 2026 年 8 月开始调试。",
         "映月桥照明什么时候开始调试？", "2026 年 8 月", "映月桥照明系统费用是多少？"),
    Case("晨露花车", "晨露花车的制作费为 840 元，装饰物另行回收。",
         "晨露花车的制作费是多少？", "840 元", "晨露花车用了多少个装饰物？"),
    Case("留声机借阅", "留声机借阅需先领取借用标签。" + "逐项登记附件。" * 110 + "留声机归还时交给林亭。",
         "留声机归还时交给谁？", "交给林亭", "留声机借阅可以借几天？"),
    Case("飞鱼纸鸢", "飞鱼纸鸢定稿后保留了折叠式尾翼和三段牵引线。",
         "飞鱼纸鸢定稿后保留了什么尾翼？", "折叠式尾翼", "飞鱼纸鸢的牵引线有多少米？"),
    Case("彩虹拼图赛", "彩虹拼图赛奖品放在入口处，由志愿者分发。",
         "彩虹拼图赛奖品放在哪里？", "入口处", "彩虹拼图赛奖品的颜色是什么？"),
    Case("星环观测笔记", "星环观测笔记要求先画草图，再填写坐标。",
         "星环观测笔记先做什么？", "先画草图", "星环观测笔记是由谁审核的？"),
)


def main():
    args = ArgumentParser(description=__doc__)
    args.add_argument("--model", required=True)
    model = args.parse_args().model
    with TemporaryDirectory() as home:
        store = Store(home, Encoder(model))
        author = store.auth(store.issue("owner", "lab", "Fixture", "studio", True))
        reader = store.auth(store.issue("owner", "lab", "Reader", "read", True))
        for item in FRESH:
            assert item.excerpt in item.body
            store.save(author, dict(title=item.title, body=item.body))

        for mode in ("fast", "smart", "deep", "explore", "auto"):
            blocked = 0

            def answer(question, depth=mode):
                nonlocal blocked
                try:
                    return agent_ask.collect(store, reader, agent_ask.Request(query=question, depth=depth))
                except ValueError as exc:
                    if str(exc) != "请移除敏感信息后重试" or not agent_tools.sensitive(question):
                        raise
                    # A privacy veto is not a correct retrieval decision. Keep
                    # the frozen sample and disclose this separate denominator.
                    if not any(case.negative == question for case in FRESH):
                        raise
                    blocked += 1
                    return dict(sources=[], needs_review=True)

            trial(mode, answer, FRESH)
            print(f"{mode} privacy refusals included in rejected={blocked}, "
                  f"retrieved negatives={len(FRESH) - blocked}", file=sys.stderr)

        def context(question):
            rows = store.context(reader, question)["items"]
            return dict(sources=[dict(title=row["title"], excerpt=row["content"]) for row in rows],
                        needs_review=False)

        trial("context", context, FRESH)


if __name__ == "__main__":
    main()
