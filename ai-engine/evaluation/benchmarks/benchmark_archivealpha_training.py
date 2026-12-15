"""Short synthetic benchmark. Does not read/write trained models or checkpoints."""
import argparse
import json,time,torch
from models.chess_net import ChessNet
from training.archive_alpha.trainer import masked_policy_loss
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--device', choices=['cpu','mps','cuda'], default='cpu')
parser.add_argument('--threads', type=int, nargs='+', default=[1,4,8])
parser.add_argument('--batch-size',type=int,default=256)
args=parser.parse_args()
if args.batch_size < 1 or min(args.threads) < 1: parser.error('Positive batch size and threads required')
device=torch.device(args.device)
def sync():
 if device.type=='mps': torch.mps.synchronize()
 elif device.type=='cuda': torch.cuda.synchronize()
for threads in args.threads:
 torch.set_num_threads(threads);torch.manual_seed(1234)
 model=ChessNet(1964).to(device);opt=torch.optim.Adam(model.parameters(),lr=.0003)
 x=torch.randint(0,2,(args.batch_size,18,8,8),device=device).float(); y=torch.zeros(args.batch_size,dtype=torch.long,device=device);v=torch.zeros(args.batch_size,device=device)
 mask=torch.zeros(args.batch_size,1964,dtype=torch.bool,device=device);mask[:,:30]=True
 criterion=torch.nn.CrossEntropyLoss(label_smoothing=.05)
 times=[]
 for step in range(5):
  sync();start=time.perf_counter();opt.zero_grad(set_to_none=True)
  p,z=model(x);loss=masked_policy_loss(p,y,mask,.05,criterion)+(z.squeeze()-v).square().mean()
  loss.backward();torch.nn.utils.clip_grad_norm_(model.parameters(),1);opt.step()
  sync()
  if step:times.append(time.perf_counter()-start)
 print(json.dumps({'device':str(device),'threads':threads,'training_positions_s':round(args.batch_size/(sum(times)/len(times)),1)}),flush=True)
 model.eval();sync();t=time.perf_counter()
 with torch.inference_mode():
  for _ in range(30):model(x[:1])
 sync()
 print(json.dumps({'threads':threads,'single_position_ms':round((time.perf_counter()-t)/30*1000,2)}),flush=True)
