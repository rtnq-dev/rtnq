"""Explicit JSON projections and optional automatic-export guard."""
import json
import unittest

from rtnq import App, Response, ValidationError, derived, model, project


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.app=App("Store")
        self.calls=[]
        def total(row):
            self.calls.append("total")
            return row.price*row.quantity
        def hidden(row):
            self.calls.append("hidden")
            raise AssertionError("Do not evaluate unselected field")
        self.Product=model("Product",name="",price=0,quantity=0,
                           internal_note="",tags=[],total=derived(total),
                           private=derived(hidden))
        self.app.register(self.Product)
        self.row=self.app.create(self.Product,name="Laptop",price=100,
                                 quantity=2,internal_note="private value",tags=[{"x":1}])

    def test_single_explicit_fields_and_id(self):
        self.assertEqual(project(self.row,"name","price"),{"name":"Laptop","price":100})
        self.assertEqual(project(self.row,"id"),{"id":self.row.id})
        self.assertEqual(self.calls,[])
        self.assertEqual(project(self.row,"total"),{"total":200})
        self.assertEqual(self.calls,["total"])

    def test_query_order_filter_and_empty_schema(self):
        self.app.create(self.Product,name="Phone",price=50)
        q=self.app.query(self.Product).order_by("price")
        self.assertEqual(project(q,"name"),[{"name":"Phone"},{"name":"Laptop"}])
        self.assertEqual(project(q.limit(0),"name"),[])
        with self.assertRaises(ValidationError):
            project(q.limit(0),"unknown")
        self.assertEqual(project(q.first(),"name"),{"name":"Phone"})

    def test_invalid_selection_fails_closed(self):
        for fields in ((),("name","name"),("*",),("_data",),("to_dict",),(1,),([],)):
            with self.subTest(fields=fields),self.assertRaises(ValidationError):
                project(self.row,*fields)
        for source in (None,{},[self.row]):
            with self.assertRaises(ValidationError):
                project(source,"name")

    def test_detached_values_and_standalone(self):
        result=project(self.row,"tags")
        result["tags"][0]["x"]=9
        self.assertEqual(self.row.tags,[{"x":1}])
        local=self.Product(name="Standalone",tags=[{"x":2}])
        self.assertEqual(project(local,"id","name"),{"id":None,"name":"Standalone"})
        project(local,"tags")["tags"].clear()
        self.assertEqual(local.tags,[{"x":2}])

    def test_temporal_views_and_staged_state(self):
        historical=self.app.at()
        branch=self.app.fork()
        branch.get(self.Product,self.row.id).price=200
        with self.app.transaction():
            self.row.price=150
            self.assertEqual(project(self.row,"price","total"),{"price":150,"total":300})
        self.assertEqual(project(historical.query(self.Product),"price"),[{"price":100}])
        self.assertEqual(project(branch.query(self.Product),"price"),[{"price":200}])
        branch.discard()
        self.assertEqual(project(self.row,"price"),{"price":150})

    def test_http_projection_and_default_compatibility(self):
        self.app.get("/legacy")(lambda:self.row)
        self.app.get("/public")(lambda:Response(project(self.row,"id","name"),200))
        code,body,_=self.app.web.dispatch("GET","/legacy")
        self.assertEqual(code,200)
        self.assertEqual(json.loads(body)["internal_note"],"private value")
        self.app.web.require_projections()
        code,body,_=self.app.web.dispatch("GET","/public")
        self.assertEqual((code,json.loads(body)),(200,{"id":self.row.id,"name":"Laptop"}))
        code,body,_=self.app.web.dispatch("GET","/legacy")
        self.assertEqual((code,json.loads(body)),(500,{"error":"Internal server error"}))
        self.assertNotIn(b"private value",body)

    def test_guard_rejects_nested_models_queries_and_empty_query(self):
        self.app.web.require_projections()
        q=self.app.query(self.Product)
        for i,source in enumerate((self.row,q,q.first(),q.limit(0))):
            path=f"/blocked/{i}"
            def handler(request,source=source):
                return {"data":[{"item":source}]}
            self.app.get(path)(handler)
            code,body,_=self.app.web.dispatch("GET",path)
            self.assertEqual(code,500)
            self.assertNotIn(b"private value",body)
        self.app.get("/allowed")(lambda:{"data":project(q,"name")})
        code,body,_=self.app.web.dispatch("GET","/allowed")
        self.assertEqual((code,json.loads(body)),(200,{"data":[{"name":"Laptop"}]}))

    def test_guard_is_adapter_local_and_allows_explicit_dicts(self):
        self.app.web.require_projections()
        self.app.get("/manual")(lambda:{"name":self.row.name})
        code,body,_=self.app.web.dispatch("GET","/manual")
        self.assertEqual((code,json.loads(body)),(200,{"name":"Laptop"}))
        other=App("Other")
        other.get("/raw")(lambda:self.row)
        code,body,_=other.web.dispatch("GET","/raw")
        self.assertEqual(code,200)
        self.assertEqual(json.loads(body)["name"],"Laptop")


if __name__=="__main__":
    unittest.main()
