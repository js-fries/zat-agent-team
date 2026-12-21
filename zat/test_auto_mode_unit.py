import io, os, tempfile, unittest
from pathlib import Path
from unittest.mock import Mock, patch
import auto_mode as a
from auto_prompt import match

try:
    import openpyxl
except ImportError:
    openpyxl=None


def excel(value):
    w=openpyxl.Workbook()
    w.active["A1"]=value
    b=io.BytesIO()
    w.save(b)
    return b.getvalue()


class Commands(unittest.TestCase):
    def test_exact(self):
        for text in ['進入"CPLD自動模式"','進入 CPLD 自動模式','進入「CPLD 自動模式」']:
            self.assertEqual(match(text,"CPLD自動模式"),"on")
        for text in ["說進入CPLD自動模式","請勿進入CPLD自動模式","[隊友] 進入CPLD自動模式"]:
            self.assertIsNone(match(text,"CPLD自動模式"))
        self.assertEqual(match("退出 CPLD 自動模式","CPLD自動模式"),"off")


@unittest.skipUnless(openpyxl,"optional Excel dependency")
class Flow(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.d=Path(temp.name)
        self.w=w=object.__new__(a.Watch)
        w.name="test"
        w.dir=self.d
        w.file=self.d/"state.json"
        w.cfg=dict(ee="EE",issue="UNIT-1",prefix="board_")
        w.s={}
        self.files={}
        self.items=[]
        w.api=Mock()
        w.api.snapshot.side_effect=lambda:dict(attachment=self.items,comment={"comments":[]})
        w.api.download.side_effect=lambda item:self.files[item["id"]]
        w.zat=Mock(return_value=True)
        w.bind=Mock(return_value=["team",1])
        base=excel("a")
        w.baseline=Mock(return_value=("board_1201.xlsx",base))
        self.add(1,"1201",base)
        w.seed()
        self.assertFalse(w.s["enabled"])
        w.s.update(enabled=True,team=["team",1])
        env=patch.dict(os.environ,CLAUDE_ZAT_AGENT="MAIN")
        env.start()
        self.addCleanup(env.stop)

    def add(self,n,rev,b,user="EE"):
        self.files[str(n)]=b
        self.items.append(dict(author=dict(name=user),filename="board_"+rev+".xlsx",
            id=str(n),created="2026-12-01T01:00:00.000+0800"))

    def test_duplicate(self):
        self.add(2,"1202",self.files["1"]+b" ")
        self.add(3,"1203",excel("different"),"self")
        self.w.action("poll",None,None)
        self.w.action("poll",None,None)
        self.w.zat.assert_not_called()
        self.assertEqual(self.w.s["generation"],0)
        self.assertEqual(self.w.api.download.call_count,2)

    def test_supersede(self):
        w=self.w
        self.add(2,"1201",excel("b"))
        w.action("poll",None,None)
        w.action("accept",1,"team")
        self.add(3,"1202",excel("c"))
        self.add(4,"1202_2",excel("d"))
        with self.assertRaisesRegex(ValueError,"superseded"):
            w.action("guard",1,"team")
        w.s=a.read(w.file)
        self.assertEqual(w.s["phase"],"dispatch")
        w.action("poll",None,None)
        self.assertEqual(w.s["aid"],"4")
        self.assertEqual([c.args[0] for c in w.zat.call_args_list],["send","halt","send","send"])
        with self.assertRaises(ValueError):
            w.action("done",1,"team")
        w.action("accept",2,"team")
        with self.assertRaisesRegex(ValueError,"mismatch"):
            w.action("guard",2,"team")
        w.baseline.return_value=(w.s["latest"],self.files["4"])
        w.action("guard",2,"team")
        with self.assertRaisesRegex(ValueError,"no verified delivery"):
            w.action("done",2,"team")
        with patch("auto_publish.confirm"):
            w.action("done",2,"team")
        self.assertEqual(w.s["phase"],"idle")

    def test_old(self):
        self.add(2,"1101",excel("older"))
        self.w.action("poll",None,None)
        self.w.zat.assert_not_called()

    def test_bad(self):
        self.add(2,"1202",b"invalid")
        with self.assertRaises(Exception):
            self.w.scan()
        self.assertEqual(a.read(self.w.file)["aid"],"1")

    def test_restart(self):
        w=self.w
        self.add(2,"1202",excel("b"))
        w.scan()
        w.s=a.read(w.file)
        w.action("poll",None,None)
        w.s=a.read(w.file)
        w.action("poll",None,None)
        self.assertEqual(w.zat.call_count,1)

    def test_no_model(self):
        for i in range(10):
            self.w.action("poll",None,None)
        self.w.api.snapshot.side_effect=TimeoutError
        with self.assertRaises(TimeoutError):
            self.w.action("poll",None,None)
        self.w.zat.assert_not_called()

    def test_year(self):
        self.add(2,"0101",excel("b"))
        self.items[-1]["created"]="2027-01-01T10:00:00+0800"
        self.assertTrue(self.w.scan())

    def test_publisher(self):
        import auto_publish as p
        api=Mock()
        api.base="https://jira.example"
        api.url=api.base+"/rest/api/2/issue/TEST-1"
        me={"name":"owner"}
        row=dict(body=p.HEADER+"old",id="34",created=a.dt.datetime.now(a.TZ).isoformat(),author=me)
        api.snapshot.return_value={"comment":{"comments":[row],"total":1}}
        api.get.return_value.json.side_effect=[me,row,{"body":row["body"]+"\n\n----\n\nnew"}]
        api.http.put.return_value.status_code=200
        api.http.put.return_value.json.return_value={"id":"34"}
        guard=Mock()
        self.assertEqual(p.comment(api,self.d,"new",guard),"34")
        guard.assert_called_once()
        self.assertEqual(api.http.put.call_args.args[0],api.url+"/comment/34")
        api.http.post.assert_not_called()

    def test_publisher_block(self):
        import auto_publish as p
        api=Mock()
        api.snapshot.return_value={"attachment":[]}
        path=self.d/"release.zip"
        path.write_bytes(b"zip")
        with self.assertRaises(ValueError):
            p.attach(api,path,Mock(side_effect=ValueError))
        api.http.post.assert_not_called()

    def test_delegate(self):
        w=self.w
        w.action("delegate",None,"team")
        self.assertTrue(a.read(w.file)["delegated"])
        w.zat.assert_not_called()
        self.add(2,"1202",excel("b"))
        w.action("poll",None,None)
        self.assertIn("環境故障",w.zat.call_args.args[-1])
        self.assertIn("INVALID",w.zat.call_args.args[-1])
        with self.assertRaisesRegex(ValueError,"wrong session"):
            w.action("normal",None,"other")
        w.action("normal",None,"team")
        self.assertFalse(w.s["delegated"])
        w.action("delegate",None,"team")
        w.action("off",None,"team")
        self.assertFalse(a.read(w.file)["delegated"])
        with self.assertRaisesRegex(ValueError,"disabled"):
            w.action("delegate",None,"team")

    def test_shared_commands(self):
        for phrase in ("FPGA自動模式","專案自動模式"):
            self.assertEqual(match("進入自動模式",phrase),"on")
            self.assertEqual(match("進入自動模式＋隊長強制裁決",phrase),"on-delegate")
            self.assertEqual(match("退出自動模式",phrase),"off")
            self.assertEqual(match("進入 CPLD 自動模式",phrase),"on")
            self.assertEqual(match("進入 CPLD 自動模式＋隊長強制裁決",phrase),"on-delegate")
            self.assertEqual(match("隊長強制裁決",phrase),"delegate")
            self.assertEqual(match("解除隊長強制裁決",phrase),"normal")
            self.assertIsNone(match("剛提到隊長強制裁決",phrase))
        self.w.zat_available=Mock(return_value=True)
        with patch.object(a.subprocess,"Popen"):
            self.w.action("on-delegate",None,"team")
            self.assertTrue(self.w.s["delegated"])
            self.w.action("on",None,"team")
            self.assertFalse(self.w.s["delegated"])

    def test_resume(self):
        import zat
        from auto_prompt import resume_question
        folder=self.d/".claude/zat-auto/board"
        folder.mkdir(parents=True)
        a.write(folder/"profile.json",dict(cwd="board"))
        a.write(folder/"state.json",dict(team=["team",1],delegated=True,enabled=True))
        with patch.object(Path,"home",return_value=self.d):
            self.assertIn("board=自動＋隊長強制裁決",resume_question("team","board",1))
            self.assertIn("本次未啟用",resume_question("team","board",2))
            self.assertIn("尚未完成設定",resume_question("other","wrong",1))
            with patch.object(zat.manifest,"load",return_value=dict(cwd="board",epoch=1)), patch.object(zat.teamops,"send",return_value=0) as send, patch("builtins.print") as out:
                with self.assertRaises(SystemExit):
                    zat.resume_result("team",0)
                out.assert_called_once()
                self.assertIn("主動問一次",out.call_args.args[0])
                with self.assertRaises(SystemExit):
                    zat.resume_result("team",0,live=True)
                send.assert_called_once()
                out.assert_called_once()
                with self.assertRaises(SystemExit):
                    zat.resume_result("team",1)
                out.assert_called_once()

    def test_disable(self):
        self.w.action("off",None,None)
        with self.assertRaisesRegex(ValueError,"disabled"):
            self.w.action("poll",None,None)

    def test_order(self):
        ranks=[a.rank(self.w.cfg,"board_"+s+".xlsx") for s in ("1201","1201_2","1201_10","1201_B")]
        self.assertEqual(ranks,sorted(ranks))
        self.assertIsNone(a.rank(self.w.cfg,"~$board_1201.xlsx"))


if __name__=="__main__":
    unittest.main()
