"""Fresh canonical source build; retain native configuration, never hashes."""
import filecmp,json,os,shutil,subprocess,tarfile,time
from pathlib import Path
WORK=Path('/work'); SOURCE=WORK/'source'
PLAN=json.loads((WORK/'configuration.json').read_text())
OUT=WORK/'build';OUT.mkdir(exist_ok=False)
record=dict(kind='fresh_fixed_source_build',status='building',system=PLAN['system'],variant=PLAN['variant'],source_commit=PLAN['source_commit'],source_path=str(SOURCE),source_archive=PLAN['source_archive'],commands=[],started_unix_ns=time.time_ns(),environment={})
env=dict(os.environ,CARGO_HOME='/work/cargo-home',CARGO_NET_OFFLINE='true',CARGO_BUILD_JOBS='16',RUSTUP_TOOLCHAIN='nightly-2026-07-21',RUSTUP_AUTO_INSTALL='0',GIT_CEILING_DIRECTORIES='/work')
OVERRIDES=('RUSTFLAGS','CARGO_ENCODED_RUSTFLAGS','CARGO_TARGET_DIR','MAKEFLAGS','MAKEOVERRIDES','GIT_DIR','GIT_WORK_TREE','GIT_INDEX_FILE','BASH_ENV')
for name in OVERRIDES:env.pop(name,None)
record['environment']={name:env.get(name) for name in (*OVERRIDES,'PATH','CARGO_HOME','RUSTUP_TOOLCHAIN','CARGO_NET_OFFLINE','CARGO_BUILD_JOBS','RUSTUP_AUTO_INSTALL','GIT_CEILING_DIRECTORIES')}
def save():
 temporary=OUT/'configuration.tmp';temporary.write_text(json.dumps(record,indent=2)+'\n');temporary.replace(OUT/'configuration.json')
def run(argv,label,capture=False,cwd=SOURCE):
 row=dict(argv=list(map(str,argv)),cwd=str(cwd),started_unix_ns=time.time_ns(),log=label+'.log');record['commands'].append(row);save()
 with (OUT/row['log']).open('xb') as log:
  result=subprocess.run(row['argv'],cwd=cwd,env=env,stdout=subprocess.PIPE if capture else log,stderr=log)
 row.update(exit_code=result.returncode,ended_unix_ns=time.time_ns());save()
 assert result.returncode==0,label
 return result.stdout

def compare_source():
 actual={}
 for parent,dirs,files in os.walk(SOURCE,followlinks=False):
  if Path(parent)==SOURCE:
   assert '.git'not in dirs
   dirs[:]=[x for x in dirs if x!='target']
  for name in list(dirs):
   path=Path(parent)/name
   if path.is_symlink():actual[str(path.relative_to(SOURCE))]=path;dirs.remove(name)
  for name in files:
   path=Path(parent)/name;actual[str(path.relative_to(SOURCE))]=path
 with tarfile.open('/inputs/'+PLAN['source_archive'])as archive:
  members={x.name:x for x in archive if not x.isdir()};assert set(actual)==set(members)
  for name,member in members.items():
   p=actual[name]
   if member.issym():assert p.is_symlink()and os.readlink(p)==member.linkname
   else:assert member.isfile()and not p.is_symlink()and p.stat().st_mode&0o111==member.mode&0o111 and p.read_bytes()==archive.extractfile(member).read(),name
 return len(actual)

def compare_iso(iso,member,reference,label):
 argv=['xorriso','-osirrox','on','-indev',str(iso),'-concat','overwrite','-',member]
 with (OUT/(label+'.log')).open('xb')as log:
  proc=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=log)
  try:
   with reference.open('rb')as stream:
    while True:
     block=proc.stdout.read(1024*1024);assert stream.read(len(block)if block else 1)==block,member
     if not block:break
   assert proc.wait(timeout=60)==0
  finally:
   if proc.poll()is None:proc.kill();proc.wait()
 return argv
try:
 assert SOURCE.resolve()==SOURCE and not SOURCE.is_symlink()and not(SOURCE/'target').exists()
 record['source_files']=compare_source();record['source_before_direct_comparison']=True
 assert subprocess.run(['git','-C',str(SOURCE),'rev-parse','--show-toplevel'],env=env,capture_output=True).returncode!=0
 record['git_context']=None
 cache=WORK/'cargo-home';assert cache.is_dir()and not list(cache.iterdir())
 run(['cp','-a','/root/.cargo/.',str(cache)],'01-seed-image-cache')
 run(['tar','-xzf','/inputs/cache-only-supplement.tar.gz','--strip-components=1','-C',str(cache)],'02-seed-cache-only-supplement')
 record['rustc']=run(['rustup','run','nightly-2026-07-21','rustc','-vV'],'03-rustc',True).decode()
 sdk=SOURCE/'target/osdk-tool/bin/cargo-osdk'
 run(['make','-C',str(SOURCE),str(sdk)],'04-sdk')
 assert sdk.is_file()and(SOURCE/'target/osdk-tool/source-location').read_text().strip()==str(SOURCE)
 run(['make','-C',str(SOURCE),'kernel_benchmark','RELEASE_LTO=1','FEATURES='+PLAN['features'],'BENCH_FEATURES='+PLAN['bench_features'],'SMP=1','MEM=64G','ARTIFACT_INITRAMFS=/inputs/artifact-initramfs.cpio.gz'],'05-kernel')
 wrapper=SOURCE/'target/osdk/asterinas-run-base/Cargo.toml'
 all_features=','.join(x for x in [PLAN['features'],PLAN['bench_features']]if x)
 meta=json.loads(run(['cargo','metadata','--manifest-path',str(wrapper),'--locked','--offline','--format-version','1','--filter-platform','x86_64-unknown-none','--features',all_features],'06-features',True))
 packages={x['id']:x for x in meta['packages']};features={}
 for node in meta['resolve']['nodes']:
  package=packages[node['id']]
  if package['name'] in ('ostd','aster-core','asterinas'):
   assert package['name']not in features
   assert Path(package['manifest_path']).is_relative_to(SOURCE)
   features[package['name']]=sorted(node['features'])
 assert set(features)=={'ostd','aster-core','asterinas'}
 for component,values in features.items():
  values=set(values)
  assert not any(any(word in x for word in ['memory_accounting','latr_count'])for x in values)
  assert ('breakdown_counters'in values)==('breakdown_counters'in PLAN['features'])
  assert ('lazy_tlb_flush_on_unmap'in values)==('lazy_tlb_flush_on_unmap'in PLAN['bench_features'])
  assert ('single_vmar_alloc'in values)==('single_vmar_alloc'in PLAN['features']and component!='ostd')
  expected={'default','cvm_guest'} if component=='ostd' else {'cvm_guest','artifact_busy_poll'}
  for feature in ['breakdown_counters','lazy_tlb_flush_on_unmap','single_vmar_alloc']:
   if feature in all_features and (feature!='single_vmar_alloc' or component!='ostd'):expected.add(feature)
  assert values==expected,(component,values,expected)
 assert 'artifact_busy_poll'in features['aster-core']and'artifact_busy_poll'in features['asterinas']
 record['features']=features
 products=WORK/'products';products.mkdir();record['products']={}
 for role,name,native in [('iso','kernel.iso','asterinas-osdk-bin.iso'),('elf','kernel.elf','asterinas-osdk-bin.elf'),('wrapper_lock','wrapper_lock','asterinas-run-base/Cargo.lock'),('wrapper_toml','wrapper_toml','asterinas-run-base/Cargo.toml')]:
  original=SOURCE/'target/osdk'/native;target=products/name;shutil.copyfile(original,target);assert filecmp.cmp(original,target,shallow=False)
  record['products'][role]=dict(path=str(target),bytes=target.stat().st_size,native_path=str(original))
 iso,elf=products/'kernel.iso',products/'kernel.elf'
 record['iso_read_commands']=[compare_iso(iso,'/boot/asterinas-osdk-bin',elf,'07-iso-elf'),compare_iso(iso,'/boot/initramfs.cpio.gz',Path('/inputs/artifact-initramfs.cpio.gz'),'08-iso-payload')]
 assert compare_source()==record['source_files'];record['source_after_direct_comparison']=True
 record['sdk']=dict(path=str(sdk),bytes=sdk.stat().st_size,canonical_source_path=str(SOURCE))
 record['payload']=dict(path='/inputs/artifact-initramfs.cpio.gz',bytes=Path('/inputs/artifact-initramfs.cpio.gz').stat().st_size)
 record['status']='built'
except BaseException as error:
 record.update(status='failed',error=repr(error));raise
finally:
 record['ended_unix_ns']=time.time_ns();save()
print(json.dumps(dict(status=record['status'],system=PLAN['system'],features=record.get('features'))),flush=True)
