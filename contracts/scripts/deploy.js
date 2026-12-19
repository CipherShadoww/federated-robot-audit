// Deploys RobotAuditLog and registers one robot per Hardhat account #1..#N.
// Writes ../deployments/localhost.json (address + ABI + robot accounts) for Python and Node.
const fs = require("fs");
const path = require("path");
const hre = require("hardhat");

async function main() {
  const numRobots = parseInt(process.env.NUM_ROBOTS || "5", 10);
  const signers = await hre.ethers.getSigners();
  if (numRobots + 1 > signers.length) throw new Error(`need ${numRobots + 1} accounts`);

  const owner = signers[0]; // account #0 = coordinator / aggregator
  const Factory = await hre.ethers.getContractFactory("RobotAuditLog", owner);
  const contract = await Factory.deploy();
  await contract.waitForDeployment();
  const address = await contract.getAddress();
  const deployTx = contract.deploymentTransaction();
  const receipt = await deployTx.wait();

  const robots = [];
  for (let i = 1; i <= numRobots; i++) {
    const name = `robot-${i}`;
    await (await contract.registerRobot(signers[i].address, name)).wait();
    robots.push({ name, address: signers[i].address, accountIndex: i });
  }

  const artifact = await hre.artifacts.readArtifact("RobotAuditLog");
  const out = {
    network: hre.network.name,
    chainId: Number((await hre.ethers.provider.getNetwork()).chainId),
    rpcUrl: "http://127.0.0.1:8545",
    address,
    deployBlock: receipt.blockNumber,
    owner: { address: owner.address, accountIndex: 0 },
    robots,
    abi: artifact.abi,
    deployedAt: new Date().toISOString(),
  };
  const outDir = path.join(__dirname, "..", "..", "deployments");
  fs.mkdirSync(outDir, { recursive: true });
  fs.writeFileSync(path.join(outDir, "localhost.json"), JSON.stringify(out, null, 2));
  console.log(`RobotAuditLog deployed at ${address} (block ${receipt.blockNumber}); ${numRobots} robots registered`);
}

main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
