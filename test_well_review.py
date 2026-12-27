"""Regression cases for review-only operations, without user projects or a live server."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from PIL import Image
from fastapi import FastAPI, HTTPException
from well_review import register, Sheet, review_span


class ReviewCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        (base / 'projects').mkdir()
        self.file = base / 'projects/s.json'
        scan = base / 's.png'
        Image.new('RGB',(140,200),'white').save(scan)
        self.catalog = [dict(id='s',well='Тест',name='1 (1)',w=140,h=200)]
        self.first = dict(name='ГК',unit='мкР/ч',x=[[0,0],[100,10]],scaleGroup='a',
                          reviewStrokes=[dict(id='user',sheet='s',points=[[50,10],[55,18]])],
                          parts=[[[40,i,1]for i in range(60)],[[44,i,1]for i in range(91,150)]])
        self.second = dict(name='ГК · шкала 2',unit='мкР/ч',inputScale=2,scaleGroup='a',
                           x2=[[0,0],[100,50]],parts=[[[16,i,2]for i in range(35,111)]])
        self.save_scan()
        app = FastAPI()
        register(app,base,lambda:self.catalog,lambda _:json.loads(self.file.read_text()),{'s':scan})
        self.api = {r.name:r.endpoint for r in app.routes}
        self.req = SimpleNamespace(headers={'origin':'http://127.0.0.1:8784'})

    def save_scan(self,n=1):
        self.file.write_text(json.dumps(dict(revision=n,drawing=dict(y=[[0,10],[199,209]],
                                           curves=[self.first,self.second]))))

    def queue(self):
        return self.api['get_review']('Тест')

    def test_local_scale_calibration_preserves_other_intervals(self):
        from well_review import flatten, value_vector
        sig=lambda:next(i['sig'] for i in self.queue()['items'] if i['kind']=='mark')
        initial=sig()
        self.first['scaleGain']=[[29,1],[35,2],[110,2],[116,1]]
        self.save_scan(2)
        self.assertEqual(sig(),initial)
        self.assertFalse(any(i['kind']=='scales' for i in self.queue()['items']))
        c=self.first
        self.assertEqual(value_vector(c,*flatten(c)[:3])[[0,29,32,35,-1]].tolist(),[4,4,6,8,4.4])
        branch=dict(self.second,scaleGain=c['scaleGain'])
        self.assertTrue(all(v==8 for v in value_vector(branch,*flatten(branch)[:3])))
        self.first['scaleGain']=[[0,1],[15,1.5],[29,1]]
        self.save_scan(3)
        self.assertNotEqual(sig(),initial)

    def test_local_zero_preserves_other_intervals_and_pixel_coordinates(self):
        from well_review import flatten, value_vector
        sig=lambda:next(i['sig'] for i in self.queue()['items'] if i['kind']=='mark')
        initial=sig()
        self.first['scaleZeroPx']=[[29,0],[35,-20],[110,-20],[116,0]]
        self.second['scaleZeroPx']=self.first['scaleZeroPx']
        self.save_scan(2)
        self.assertEqual(sig(),initial)
        x,y,t,_=flatten(self.first)
        self.assertEqual(value_vector(self.first,x,y,t)[[0,29,32,35,-1]].tolist(),[4,4,5,6,4.4])
        self.assertEqual(x[35],40)
        self.assertTrue(all(v==18 for v in value_vector(self.second,*flatten(self.second)[:3])))
        self.first['scaleZeroPx']=[[0,0],[15,-20],[29,0]]
        self.save_scan(3)
        self.assertNotEqual(sig(),initial)

    def test_depth_tie_does_not_move_ink_or_extrapolate(self):
        import numpy as np
        from well_review import depth_rows
        c=dict(depthTies=[[1,1],[9,6],[12,12]])
        y=np.array([0,1,5,9,10,12,16])
        self.assertEqual(depth_rows(c,y).tolist(),[0,1,3.5,6,8,12,16])
        self.assertEqual(y.tolist(),[0,1,5,9,10,12,16])

    def test_scales_cover_gap_and_compare_values(self):
        items=self.queue()['items']
        self.assertNotIn('gap',[i['kind']for i in items])
        self.assertIn('scales',[i['kind']for i in items])
        self.assertIn('mark',[i['kind']for i in items])
        self.second['parts']=[]
        self.save_scan(2)
        gaps=[i for i in self.queue()['items'] if i['kind']=='gap']
        self.assertEqual(gaps[0]['depth'],[69.,101.])

    def test_review_is_independent_and_conflict_checked(self):
        original=self.file.read_bytes()
        q=self.queue()
        i=next(v for v in q['items'] if v['kind']=='mark')
        request=dict(well='Тест',id=i['id'],version=q['version'],token=q['token'],
                     state='approved',note='готово',strokes=[[[11,9],[13,11]]])
        self.api['save_review'](self.req,request)
        self.assertEqual(original,self.file.read_bytes())
        with self.assertRaises(HTTPException)as exc:self.api['save_review'](self.req,request)
        self.assertEqual(exc.exception.status_code,409)
        self.first['parts'][1][18][0]+=1
        self.save_scan(2)
        item=lambda:next(v for v in self.queue()['items'] if v['id']==i['id'])
        self.assertEqual(item()['state'],'approved')
        self.first['parts'][0][14][0]+=3
        self.save_scan(3)
        self.assertEqual(item()['state'],'corrected')
        self.assertEqual(item()['note'],'готово')
        self.assertEqual(item()['strokes'],request['strokes'])
        with self.assertRaises(HTTPException)as exc:self.api['save_review'](self.req,dict(request,version=1))
        self.assertEqual(exc.exception.status_code,409)

    def test_absence_of_ink_and_invalid_axis(self):
        self.second['x2']=[]
        self.save_scan(2)
        q=self.queue()
        self.assertIn('axis',[v['kind']for v in q['items']])
        item=next(v for v in q['items']if v['kind']=='mark')
        res=self.api['variant']('Тест',item['id'],q['token'])
        self.assertIsNone(res['points'])

    def test_paired_jump_needs_an_independent_trace(self):
        x=[80]*15+[30]*18+[91]*15
        self.first['parts']=[[[v,i,1] for i,v in enumerate(x)]]
        self.second['parts']=[[[31,i,2] for i in range(len(x))]]
        sh=Sheet(self.catalog[0],dict(curves=[self.first,self.second],y=[[0,0],[100,10]]),None)
        self.assertEqual(sh.excursion(0,32),[14,33])
        self.assertEqual(sh.excursion(0,14),[14,33])
        it=dict(lo=32,hi=33,sheet='s',curve=0,kind='jump',excursion=sh.excursion(0,32))
        self.assertEqual(review_span(it,{'s':sh},[],None)['depth'],[1.4,3.3])
        self.assertEqual(review_span(it,{'s':sh},[[[39,9],[39,37]]],None)['depth'],[.9,3.7])
        sh.data[0][2,16]=2
        self.assertIsNone(sh.excursion(0,32))
        sh.data[0][2,16]=1
        sh.data[1][3,20:]=1
        self.assertIsNone(sh.excursion(0,32))
        sh.data[1][3,:]=0
        sh.data[1][0,:]=60
        self.assertIsNone(sh.excursion(0,32))

    def test_custom_interval_is_saved_without_modifying_curve(self):
        original=self.file.read_bytes()
        q=self.queue()
        it=next(v for v in q['items'] if v['kind']=='mark')
        req=dict(well='Тест',id=it['id'],state='fix',token=q['token'],version=q['version'],
                 strokes=[[[41,10],[45,11]]],note='проверить')
        for bad in ([90,90],[88,70],[0,200],[None,20],[-1,25],[8,2.4]):
            with self.assertRaises(HTTPException):
                self.api['save_review'](self.req,dict(req,interval=bad))
        save=self.api['save_review'](self.req,dict(req,interval=[103,124]))
        get=lambda:next(v for v in self.queue()['items'] if v['id']==it['id'])
        self.assertEqual(get()['depth'],[113.,134.])
        self.assertEqual(get()['state'],'fix')
        self.assertEqual(get()['autoInterval'],[10,18])
        self.assertEqual(self.file.read_bytes(),original)
        self.first['parts'][1][18][0]+=1
        self.save_scan(2)
        self.assertEqual(get()['state'],'corrected')
        req.update(version=save['version'],token=self.queue()['token'],interval=None)
        self.api['save_review'](self.req,req)
        self.assertEqual(get()['depth'],it['depth'])
        self.assertEqual(get()['strokes'],req['strokes'])


if __name__=='__main__':unittest.main()
