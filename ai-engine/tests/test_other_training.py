import json
import threading
import chess
import chess.engine
import pytest
import torch
import training.supervised.stockfish_trainer as trainer
import datasets.labeling.precompute_stockfish as precompute
import training.supervised.train_csv as csvtrainer


def test_teacher_value_is_relative_to_side_to_move():
    board = chess.Board(); board.push_uci('e2e4')
    class Engine:
        def analyse(self, board, limit):
            return {'pv': [chess.Move.from_uci('e7e5')],
                    'score': chess.engine.PovScore(chess.engine.Cp(400), chess.WHITE), 'depth': 8}
    label = precompute.analyse_label(Engine(), board, .01)
    assert label['move'] == 'e7e5' and label['value'] < -.7
    assert label['value_pov'] == 'side_to_move'


def test_legacy_labels_do_not_train_false_draws(tmp_path):
    mapping = tmp_path/'mapping.json'; labels=tmp_path/'labels.json'
    mapping.write_text('["e2e4"]'); labels.write_text(json.dumps({chess.Board().fen(): 'e2e4'}))
    dataset = trainer.PrecomputedDataset(labels,mapping,include_value=True)
    assert torch.isnan(torch.tensor(dataset[0][2]))
    class Model(torch.nn.Module):
        def __init__(self):
            super().__init__(); self.p=torch.nn.Parameter(torch.zeros(2)); self.v=torch.nn.Parameter(torch.ones(1))
        def forward(self,x): return self.p[None], self.v[None]
    model=Model()
    loss,_=trainer.training_loss(model,torch.zeros(1),torch.tensor([0]),torch.tensor([float('nan')]),torch.nn.CrossEntropyLoss(),1.)
    loss.backward()
    assert model.v.grad is None


def test_same_board_counters_stay_in_same_split():
    board=chess.Board(); first=board.fen()
    board.halfmove_clock=12; board.fullmove_number=20
    class Dataset: samples=[(first,'e2e4'),(board.fen(),'e2e4')]
    for seed in range(10):
        try: train,val=trainer.split_indices(Dataset(),.5,seed)
        except ValueError: continue  # Both rows in the same split => empty other split.
        pytest.fail('Identical board states leaked across train and validation')


def test_csv_prefetch_stops_without_reading_remaining_dataset():
    closed=threading.Event(); consumed=[]
    def source():
        try:
            for i in range(100000): consumed.append(i); yield i
        finally: closed.set()
    stream=csvtrainer.prefetch(source(),1)
    assert next(stream)==0
    stream.close()
    assert closed.is_set() and len(consumed)<10


@pytest.mark.parametrize('args',[['--batch-size','0'],['--val-fraction','1'],['--chunk-size','0'],['--prefetch','-1']])
def test_csv_invalid_parameters_fail_before_loading(args):
    with pytest.raises(SystemExit) as exc: csvtrainer.main(args)
    assert exc.value.code==2


def test_stockfish_resume_matches_uninterrupted_run(tmp_path,monkeypatch):
    monkeypatch.chdir(tmp_path)
    board=chess.Board(); labels={}
    for move in ('e2e4','e7e5','g1f3','b8c6'):
        labels[board.fen()]={'move':move,'value':.3}; board.push_uci(move)
    (tmp_path/'labels.json').write_text(json.dumps(labels))
    from config import paths
    monkeypatch.setattr(paths, "MAPPING", tmp_path / "move_mapping.json")
    (tmp_path/'move_mapping.json').write_text(json.dumps(['e2e4','e7e5','g1f3','b8c6']))
    class Tiny(torch.nn.Module):
        def __init__(self,n):
            super().__init__(); self.p=torch.nn.Parameter(torch.randn(n));self.v=torch.nn.Parameter(torch.zeros(1))
        def forward(self,x): return self.p.expand(len(x),-1),self.v.expand(len(x),1)
    monkeypatch.setattr(trainer,'ChessNet',Tiny)
    args=['--labels-path','labels.json','--epochs','2','--batch-size','2','--device','cpu','--threads','1','--val-fraction','0']
    trainer.main(args+['--model-path','full.pth'])
    real_save=trainer.atomic_torch_save
    def stop_after_epoch(value,path):
        real_save(value,path)
        if str(path).endswith('.resume.pt'): raise InterruptedError('test interruption')
    monkeypatch.setattr(trainer,'atomic_torch_save',stop_after_epoch)
    with pytest.raises(InterruptedError): trainer.main(args+['--model-path','resumed.pth'])
    monkeypatch.setattr(trainer,'atomic_torch_save',real_save)
    trainer.main(args+['--model-path','resumed.pth','--resume'])
    full=torch.load('full.pth',weights_only=True);resumed=torch.load('resumed.pth',weights_only=True)
    for key in full: assert torch.equal(full[key],resumed[key])
