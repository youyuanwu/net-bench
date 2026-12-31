@minLength(1)
param location string

@minLength(1)
param namePrefix string
param adminUsername string

@secure()
param adminPublicKey string

@description('Controller public IP or CIDR permitted to connect over SSH.')
@minLength(1)
param sshSource string

param serverSize string
param clientSize string = serverSize

type availabilityZone = '' | '1' | '2' | '3'

@description('Server availability zone. Set just one zone for both VMs, or leave both empty for regional placement.')
param serverZone availabilityZone = ''

@description('Client availability zone. Set a different zone from the server for cross-zone placement.')
param clientZone availabilityZone = ''

@description('Request a PPG for regional placement. Same-zone always uses one; cross-zone forbids one.')
param usePpg bool = false

@allowed([
  'rdma'
  'dpdk'
  'combined'
])
param profile string = 'rdma'

var sizes = [serverSize, clientSize]
var zones = [
  empty(serverZone) ? clientZone : serverZone
  empty(clientZone) ? serverZone : clientZone
]
var placement = [for zone in zones: empty(zone) ? null : [zone]]
var topology = empty(zones[0]) ? 'regional' : (zones[0] == zones[1] ? 'same-zone' : 'cross-zone')
var sharedPpg = topology == 'same-zone' || usePpg
var tags = {
  workload: 'net-bench'
  profile: profile
  topology: topology
  ppg: sharedPpg ? 'true' : 'false'
}
var dualNic = profile != 'rdma'
var subnets = dualNic ? ['subnet', 'data'] : ['subnet']

resource nsg 'Microsoft.Network/networkSecurityGroups@2024-05-01' = {
  name: '${namePrefix}-nsg'
  location: location
  tags: tags
  properties: {
    securityRules: [
      {
        name: 'AllowSSHInbound'
        properties: {
          priority: 1000
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '22'
          sourceAddressPrefix: sshSource
          destinationAddressPrefix: '*'
        }
      }
    ]
  }
}

resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: '${namePrefix}-vnet'
  location: location
  tags: tags
  properties: {
    addressSpace: {
      addressPrefixes: [
        '10.0.0.0/16'
      ]
    }
    subnets: [for (name, i) in subnets: {
      name: '${namePrefix}-${name}'
      properties: {
        addressPrefix: '10.0.${i + 1}.0/24'
        networkSecurityGroup: {
          id: nsg.id
        }
      }
    }]
  }
}

resource publicIps 'Microsoft.Network/publicIPAddresses@2024-05-01' = [for (size, i) in sizes: {
  name: '${namePrefix}-pip-${i}'
  location: location
  tags: tags
  zones: placement[i]
  sku: {
    name: 'Standard'
  }
  properties: {
    publicIPAllocationMethod: 'Static'
  }
}]

// MANA only advertises RDMA-CM on port 1, including on dual-NIC VMs.
resource nics 'Microsoft.Network/networkInterfaces@2026-07-01' = [for (size, i) in sizes: {
  name: '${namePrefix}-nic-${i}'
  location: location
  tags: tags
  properties: {
    enableAcceleratedNetworking: true
    enableGuestRdma: profile != 'dpdk'
    ipConfigurations: [
      {
        name: 'ipconfig1'
        properties: {
          subnet: {
            id: '${vnet.id}/subnets/${namePrefix}-subnet'
          }
          privateIPAllocationMethod: 'Dynamic'
          publicIPAddress: {
            id: publicIps[i].id
          }
        }
      }
    ]
  }
}]

resource dataNics 'Microsoft.Network/networkInterfaces@2026-07-01' = [for (size, i) in sizes: if (dualNic) {
  name: '${namePrefix}-data-nic-${i}'
  location: location
  tags: tags
  properties: {
    enableAcceleratedNetworking: true
    enableGuestRdma: false
    ipConfigurations: [
      {
        name: 'ipconfig1'
        properties: {
          subnet: {
            id: '${vnet.id}/subnets/${namePrefix}-data'
          }
          privateIPAllocationMethod: 'Dynamic'
        }
      }
    ]
  }
}]

resource ppg 'Microsoft.Compute/proximityPlacementGroups@2024-07-01' = if (sharedPpg) {
  name: '${namePrefix}-ppg'
  location: location
  tags: tags
  zones: zones[0] == zones[1] ? placement[0] : fail('A proximity placement group cannot span availability zones.')
  properties: {
    proximityPlacementGroupType: 'Standard'
    intent: {
      vmSizes: union([serverSize], [clientSize])
    }
  }
}

resource vms 'Microsoft.Compute/virtualMachines@2024-07-01' = [for (size, i) in sizes: {
  name: '${namePrefix}-vm-${i}'
  location: location
  tags: tags
  zones: placement[i]
  properties: {
    proximityPlacementGroup: sharedPpg ? {
      id: ppg.id
    } : null
    hardwareProfile: {
      vmSize: size
    }
    osProfile: {
      computerName: '${namePrefix}-vm-${i}'
      adminUsername: adminUsername
      linuxConfiguration: {
        disablePasswordAuthentication: true
        ssh: {
          publicKeys: [
            {
              path: '/home/${adminUsername}/.ssh/authorized_keys'
              keyData: adminPublicKey
            }
          ]
        }
      }
    }
    storageProfile: {
      imageReference: {
        publisher: 'Canonical'
        offer: 'ubuntu-26_04-lts'
        sku: 'server'
        version: 'latest'
      }
      osDisk: {
        createOption: 'FromImage'
        managedDisk: {
          storageAccountType: 'Premium_LRS'
        }
      }
    }
    networkProfile: {
      networkInterfaces: concat([
        {
          id: nics[i].id
          properties: {
            primary: true
          }
        }
      ], dualNic ? [
        {
          id: dataNics[i]!.id
          properties: {
            primary: false
          }
        }
      ] : [])
    }
  }
}]

output deploymentTopology string = topology
output deploymentProfile string = profile
output proximityPlacementGroupId string? = sharedPpg ? ppg.id : null
output endpoints array = [for (size, i) in sizes: {
  role: i == 0 ? 'server' : 'client'
  name: vms[i].name
  region: location
  zone: empty(zones[i]) ? null : zones[i]
  vmSize: size
}]
