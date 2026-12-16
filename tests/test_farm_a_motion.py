import unittest
import numpy as np
from src.tasks.farm.warehouse_scan import scroll_motion_proof as proof
from src.tasks.farm.warehouse_scan import seed_swipe_adapter as geometry
from src.tasks.farm.warehouse_scan import seed_swipe_motion as motion


class AScrollProof(unittest.TestCase):
    def test_coordinate_contract_and_refuse_unready_drag(self):
        r=proof.STRIP
        self.assertEqual((r.left,r.top,r.right,r.bottom),(304,930,1582,1016))
        def forbidden(*args, **kwargs):
            self.fail('unconfirmed scan issued input')
        self.assertFalse(geometry.drag_seed_strip(1, r, (1300, 960), (1171, 960),
            ready=lambda: False, move=forbidden, mouse=None))
        x,y=geometry.card_drag_points(r,(360,750,1300),960,"left")
        self.assertEqual((x,y),((1300,960),(1171,960)))
        self.assertIsNone(geometry.card_drag_points(r,(304,1582),960,"left"))
        self.assertIsNone(geometry.overlap_drag_points(r,(1370,),960,"right",190,right_origin=True))

    def test_offset_and_zero_art(self):
        image=np.random.default_rng(123).integers(0,256,(86,1278),dtype=np.uint8)
        self.assertEqual(motion.horizontal_offset(image,image),0)
        self.assertIsNone(motion.horizontal_offset(np.zeros_like(image),np.zeros_like(image)))

    def test_forward_guard_does_not_invent_evidence(self):
        for direction in ("left","right","up"):
            self.assertIsNone(proof.forward_rebound_shift([],[],(),(),None,150,direction=direction))
        self.assertEqual(proof._rebound_trace("right",None,[],[]),((),()))
